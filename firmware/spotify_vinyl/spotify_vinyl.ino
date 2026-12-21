#include <Arduino.h>
#include <SPI.h>
#include <Adafruit_GFX.h>
#include <Adafruit_GC9A01A.h>
#include <math.h>
#include "esp_heap_caps.h"
#include <freertos/semphr.h>
#include <driver/spi_master.h>
#include <esp_idf_version.h>

// Same wiring as your working display test.
#define TFT_SCLK 12
#define TFT_MOSI 11
#define TFT_CS   10
#define TFT_DC    9
#define TFT_RST   8

// Analog controls: rotary pots ADC inputs 1, 2, 4. All controls share 3.3 V/GND.
constexpr uint8_t POT_PINS[3] = {1, 2, 4};
constexpr uint32_t POT_REPORT_MS = 65;
uint32_t lastPotReport = 0;
uint32_t lastPotSent = 0;
int lastPot[3] = {-1000, -1000, -1000};

// Three normally-open buttons (optional): GPIO5, GPIO6, GPIO7 to GND.
// The host interprets BTN as previous / play-pause / next.
constexpr uint8_t BTN_PINS[3] = {5, 6, 7};
bool btnStable[3] = {HIGH, HIGH, HIGH};
bool btnPrevious[3] = {HIGH, HIGH, HIGH};
uint32_t btnChangedAt[3] = {0, 0, 0};

// UART is full-duplex; the receiver owns RX and this mutex serializes TX lines.
SemaphoreHandle_t serialTxMutex = nullptr;

void sendLine(const char* line) {
  if (xSemaphoreTake(serialTxMutex, portMAX_DELAY) == pdTRUE) {
    Serial.println(line);
    xSemaphoreGive(serialTxMutex);
  }
}

void sendControlsIfNeeded() {
  const uint32_t now = millis();
  if (now - lastPotReport >= POT_REPORT_MS) {
    lastPotReport = now;
    int current[3];
    bool changed = false;
    for (int i = 0; i < 3; ++i) {
      current[i] = map(analogRead(POT_PINS[i]), 0, 4095, 0, 100);
      current[i] = constrain(current[i], 0, 100);
      if (abs(current[i] - lastPot[i]) >= 2) changed = true;
    }
    if (changed || now - lastPotSent >= 500) {
      if (changed) {
        for (int i = 0; i < 3; ++i) lastPot[i] = current[i];
      }
      char line[40];
      snprintf(line, sizeof(line), "POT,%d,%d,%d", lastPot[0], lastPot[1], lastPot[2]);
      sendLine(line);
      lastPotSent = now;
    }
  }
  for (int i = 0; i < 3; ++i) {
    const bool raw = digitalRead(BTN_PINS[i]);
    if (raw != btnPrevious[i]) btnChangedAt[i] = now;
    btnPrevious[i] = raw;
    if (now - btnChangedAt[i] > 25 && raw != btnStable[i]) {
      btnStable[i] = raw;
      if (raw == LOW) {
        char line[12];
        snprintf(line, sizeof(line), "BTN,%d", i + 1);
        sendLine(line);
      }
    }
  }
}

// Independent high-priority control polling, even while a COV3 frame is arriving.
void controlsTask(void*) {
  for (;;) {
    sendControlsIfNeeded();
    vTaskDelay(pdMS_TO_TICKS(5) ? pdMS_TO_TICKS(5) : 1);
  }
}

constexpr int W = 240;
constexpr int H = 240;
constexpr int PIXELS = W * H;
constexpr float DEGREES_PER_SECOND = 12.0f; // Change to 8.0 for slower, 20.0 for faster
constexpr uint32_t TARGET_FRAME_MS = 8;  // measured from the start of rendering
constexpr uint32_t LCD_SPI_HZ = 80000000;  // user-tested 80 MHz
constexpr bool ENABLE_LCD_DMA = true;     // false = original Adafruit transport

Adafruit_GC9A01A tft(TFT_CS, TFT_DC, TFT_RST);
uint16_t* cover = nullptr; // original RGB565, stays unchanged
uint16_t* frame = nullptr; // rotated output, contiguous framebuffer
uint16_t* incoming = nullptr; // incoming album art (separate from rotating cover)
uint16_t* previousCover = nullptr; // previous album art used only during crossfade
bool hasCover = false;
constexpr size_t IMAGE_BYTES = PIXELS * sizeof(uint16_t);
uint32_t lastFrame = 0;

// Double-buffered display pipeline: frame is rendered in PSRAM; dmaPixels
// is a separate internal DMA-capable buffer holding the last submitted frame.
// Only loop()/setup() own the display peripheral.
uint16_t* dmaPixels = nullptr;
spi_device_handle_t lcdDma = nullptr;
spi_transaction_t pixelTx = {};
bool dmaBusStarted = false;
bool dmaEnabled = false;
bool dmaPending = false;
bool dmaFault = false;
uint32_t statsSince = 0, statsFrames = 0;
uint64_t statsRenderUs = 0, statsWaitUs = 0;
uint32_t animationStarted = 0;
constexpr uint32_t FADE_MS = 450; // Crossfade length; set 0 to disable
uint32_t fadeStarted = 0;
bool fading = false;
volatile bool newCoverReady = false;
portMUX_TYPE coverMux = portMUX_INITIALIZER_UNLOCKED;

// The receiver runs on the other ESP32-S3 core and never modifies the
// currently displayed cover or the framebuffer used by the renderer.
static uint32_t crc32_bytes(const uint8_t* data, size_t len) {
  uint32_t crc = 0xFFFFFFFFu;
  for (size_t i = 0; i < len; i++) {
    crc ^= data[i];
    for (int bit = 0; bit < 8; bit++) {
      crc = (crc >> 1) ^ (0xEDB88320u & (0u - (crc & 1u)));
    }
  }
  return crc ^ 0xFFFFFFFFu;
}

static bool receiveExactly(uint8_t* dst, size_t size) {
  size_t done = 0;
  uint32_t lastByteAt = millis();
  while (done < size) {
    int count = Serial.available();
    if (count > 0) {
      size_t n = Serial.readBytes(dst + done, min((size_t)count, size - done));
      if (n) { done += n; lastByteAt = millis(); }
    } else {
      if (millis() - lastByteAt > 3000) return false;
      vTaskDelay(1);
    }
  }
  return true;
}

void receiverTask(void*) {
  uint8_t magic[4] = {0, 0, 0, 0};
  for (;;) {
    int byteRead = Serial.read();
    if (byteRead < 0) { vTaskDelay(1); continue; }
    magic[0] = magic[1]; magic[1] = magic[2];
    magic[2] = magic[3]; magic[3] = (uint8_t)byteRead;
    if (memcmp(magic, "COV3", 4) != 0) continue;
    memset(magic, 0, sizeof(magic));

    uint8_t header[8];
    if (!receiveExactly(header, sizeof(header))) { sendLine("ERR_HEADER"); continue; }
    uint32_t len = (uint32_t)header[0] | ((uint32_t)header[1] << 8) |
                   ((uint32_t)header[2] << 16) | ((uint32_t)header[3] << 24);
    uint32_t crc = (uint32_t)header[4] | ((uint32_t)header[5] << 8) |
                   ((uint32_t)header[6] << 16) | ((uint32_t)header[7] << 24);
    if (len != IMAGE_BYTES) { sendLine("ERR_LENGTH"); continue; }
    if (!receiveExactly((uint8_t*)incoming, IMAGE_BYTES)) {
      sendLine("ERR_TIMEOUT");
      continue;
    }
    // One CRC verification only, after the complete frame arrives.
    if (crc32_bytes((const uint8_t*)incoming, IMAGE_BYTES) != crc) {
      sendLine("ERR_CRC");
      continue;
    }

    portENTER_CRITICAL(&coverMux);
    newCoverReady = true;
    portEXIT_CRITICAL(&coverMux);
    // Don't overwrite incoming while the display task has not swapped it.
    for (;;) {
      portENTER_CRITICAL(&coverMux);
      bool ready = newCoverReady;
      portEXIT_CRITICAL(&coverMux);
      if (!ready) break;
      vTaskDelay(1);
    }
    sendLine("OK");
  }
}

void showMessage(const char* line1, const char* line2) {
  tft.fillScreen(GC9A01A_BLACK);
  tft.setTextColor(GC9A01A_WHITE);
  tft.setTextSize(2);
  tft.setCursor(28, 87);
  tft.println(line1);
  tft.setTextSize(1);
  tft.setCursor(48, 136);
  tft.println(line2);
}

// Complete frame, original synchronous Adafruit path (also used for fallback).
void pushFrameBlocking() {
  tft.startWrite();
  tft.setAddrWindow(0, 0, W, H);
  tft.writePixels(frame, PIXELS, true, false);
  tft.endWrite();
}

void resumeAdafruit() {
  // No IDF device may remain bound to the bus when Arduino SPI resumes.
  SPI.begin(TFT_SCLK, -1, TFT_MOSI, TFT_CS);
  tft.begin();
  tft.setRotation(0);
  tft.setSPISpeed(LCD_SPI_HZ);
}

// Called only with no transaction in flight.
void releaseDma() {
  if (lcdDma) {
    spi_bus_remove_device(lcdDma);
    lcdDma = nullptr;
  }
  if (dmaBusStarted) {
    spi_bus_free(SPI2_HOST);
    dmaBusStarted = false;
  }
  if (dmaPixels) {
    heap_caps_free(dmaPixels);
    dmaPixels = nullptr;
  }
  dmaEnabled = false;
}

bool beginDmaDisplay() {
  if (!ENABLE_LCD_DMA) return false;
  // A single full internal buffer is enough: rendering uses the separate
  // PSRAM framebuffer. If there is no contiguous internal memory, do not
  // sacrifice the working display, controls or image quality.
  dmaPixels = (uint16_t*)heap_caps_malloc(
      IMAGE_BYTES, MALLOC_CAP_DMA | MALLOC_CAP_INTERNAL | MALLOC_CAP_8BIT);
  if (!dmaPixels) {
    sendLine("STAT,DMA_FALLBACK,NO_INTERNAL_RAM");
    return false;
  }

  // Panel has already been initialized by Adafruit. Release Arduino's
  // peripheral before taking ownership through the ESP-IDF SPI driver.
  SPI.end();
  pinMode(TFT_CS, OUTPUT);
  digitalWrite(TFT_CS, HIGH);
  pinMode(TFT_DC, OUTPUT);
  digitalWrite(TFT_DC, HIGH);

  spi_bus_config_t bus = {};
  bus.mosi_io_num = TFT_MOSI;
  bus.miso_io_num = -1;
  bus.sclk_io_num = TFT_SCLK;
  bus.quadwp_io_num = -1;
  bus.quadhd_io_num = -1;
#if ESP_IDF_VERSION_MAJOR >= 5
  bus.data4_io_num = -1;
  bus.data5_io_num = -1;
  bus.data6_io_num = -1;
  bus.data7_io_num = -1;
#endif
  bus.max_transfer_sz = IMAGE_BYTES;
  esp_err_t err = spi_bus_initialize(SPI2_HOST, &bus, SPI_DMA_CH_AUTO);
  if (err == ESP_OK) {
    dmaBusStarted = true;
    spi_device_interface_config_t dev = {};
    dev.mode = 0;
    dev.clock_speed_hz = LCD_SPI_HZ;
    dev.spics_io_num = -1; // CS stays asserted across commands and the full DMA transfer.
    dev.queue_size = 1;
    dev.flags = SPI_DEVICE_HALFDUPLEX;
    err = spi_bus_add_device(SPI2_HOST, &dev, &lcdDma);
  }
  if (err != ESP_OK) {
    releaseDma();
    resumeAdafruit();
    char line[64];
    snprintf(line, sizeof(line), "STAT,DMA_FALLBACK,INIT_%d", (int)err);
    sendLine(line);
    return false;
  }
  dmaEnabled = true;
  sendLine("STAT,DMA_ON");
  return true;
}

// All address/command transfers finish before the full-frame DMA is queued.
// tx_data is inline; each command is at most 4 bytes.
bool lcdWriteSmall(bool data, const uint8_t* bytes, size_t len) {
  digitalWrite(TFT_DC, data ? HIGH : LOW);
  spi_transaction_t t = {};
  t.flags = SPI_TRANS_USE_TXDATA;
  t.length = len * 8;
  memcpy(t.tx_data, bytes, len);
  return spi_device_polling_transmit(lcdDma, &t) == ESP_OK;
}

bool lcdCommand(uint8_t cmd) {
  return lcdWriteSmall(false, &cmd, 1);
}

bool lcdStartFrame() {
  const uint8_t xs[] = {0, 0, (uint8_t)((W - 1) >> 8), (uint8_t)(W - 1)};
  const uint8_t ys[] = {0, 0, (uint8_t)((H - 1) >> 8), (uint8_t)(H - 1)};
  digitalWrite(TFT_CS, LOW);
  if (!lcdCommand(0x2A) || !lcdWriteSmall(true, xs, sizeof(xs)) ||
      !lcdCommand(0x2B) || !lcdWriteSmall(true, ys, sizeof(ys)) ||
      !lcdCommand(0x2C)) {
    digitalWrite(TFT_CS, HIGH);
    return false;
  }
  digitalWrite(TFT_DC, HIGH);
  return true;
}

void pushFrame() {
  if (dmaFault) return;
  if (!dmaEnabled) {
    pushFrameBlocking();
    ++statsFrames;
    return;
  }

  // Rendering the next frame ran while the previous DMA transaction was
  // active. Reap it before touching the descriptor or DMA buffer.
  const uint32_t waitStart = micros();
  if (dmaPending) {
    spi_transaction_t* done = nullptr;
    const esp_err_t err = spi_device_get_trans_result(lcdDma, &done, portMAX_DELAY);
    if (err != ESP_OK || done != &pixelTx) {
      // Unknown ownership of an in-flight transaction: never overwrite/free
      // its buffer. Stop display writes until reset; controls remain alive.
      digitalWrite(TFT_CS, HIGH);
      sendLine("STAT,DMA_STOP,RESULT_ERROR");
      dmaFault = true;
      return;
    }
    dmaPending = false;
    digitalWrite(TFT_CS, HIGH);
    ++statsFrames;
  }
  statsWaitUs += (uint32_t)(micros() - waitStart);

  // GC9A01 expects the high RGB565 byte first. PSRAM stores native little
  // endian uint16_t; the separate DMA buffer contains wire-order bytes.
  for (size_t i = 0; i < PIXELS; ++i) {
    dmaPixels[i] = __builtin_bswap16(frame[i]);
  }

  bool queued = false;
  if (lcdStartFrame()) {
    memset(&pixelTx, 0, sizeof(pixelTx));
    pixelTx.length = IMAGE_BYTES * 8;
    pixelTx.tx_buffer = dmaPixels;
    queued = spi_device_queue_trans(lcdDma, &pixelTx, portMAX_DELAY) == ESP_OK;
  }
  if (queued) {
    dmaPending = true;
    // Do not wait: loop() can render the next frame into PSRAM immediately.
    return;
  }

  // No outstanding transaction here; the legacy path can safely take over.
  digitalWrite(TFT_CS, HIGH);
  releaseDma();
  resumeAdafruit();
  sendLine("STAT,DMA_FALLBACK,QUEUE_ERROR");
  pushFrameBlocking();
  ++statsFrames;
}

// RGB565 bilinear interpolation reduces shimmering of details while rotating.
static inline uint16_t smoothSample(const uint16_t* source, int32_t sx, int32_t sy) {
  const int x0 = sx >> 16;
  const int y0 = sy >> 16;
  if ((unsigned)x0 >= 239 || (unsigned)y0 >= 239) {
    // Screen edges: clamp instead of reading out of bounds.
    const int x = constrain((sx + 32768) >> 16, 0, 239);
    const int y = constrain((sy + 32768) >> 16, 0, 239);
    return source[y * W + x];
  }
  const unsigned fx = (sx >> 8) & 255;
  const unsigned fy = (sy >> 8) & 255;
  const uint16_t a = source[y0 * W + x0];
  const uint16_t b = source[y0 * W + x0 + 1];
  const uint16_t c = source[(y0 + 1) * W + x0];
  const uint16_t d = source[(y0 + 1) * W + x0 + 1];
  // Two linear interpolations in each direction, per RGB565 component.
  const unsigned w00 = ((256 - fx) * (256 - fy)) >> 8;
  const unsigned w10 = (fx * (256 - fy)) >> 8;
  const unsigned w01 = ((256 - fx) * fy) >> 8;
  const unsigned w11 = (fx * fy) >> 8;
  const unsigned red = ((((a >> 11) & 31) * w00 + ((b >> 11) & 31) * w10 +
                         ((c >> 11) & 31) * w01 + ((d >> 11) & 31) * w11) + 128) >> 8;
  const unsigned green = ((((a >> 5) & 63) * w00 + ((b >> 5) & 63) * w10 +
                           ((c >> 5) & 63) * w01 + ((d >> 5) & 63) * w11) + 128) >> 8;
  const unsigned blue = (((a & 31) * w00 + (b & 31) * w10 +
                          (c & 31) * w01 + (d & 31) * w11) + 128) >> 8;
  return ((min(red,31u)) << 11) | ((min(green,63u)) << 5) | min(blue,31u);
}

// RGB565 crossfade between two individually rotated pixels (0..256 opacity).
static inline uint16_t blend565(uint16_t oldColor, uint16_t newColor, uint32_t amount) {
  const uint32_t inv = 256 - amount;
  const uint32_t r = (((oldColor >> 11) & 31) * inv + ((newColor >> 11) & 31) * amount + 128) >> 8;
  const uint32_t g = (((oldColor >> 5) & 63) * inv + ((newColor >> 5) & 63) * amount + 128) >> 8;
  const uint32_t b = ((oldColor & 31) * inv + (newColor & 31) * amount + 128) >> 8;
  return (r << 11) | (g << 5) | b;
}

void drawVinyl(float degrees) {
  const uint32_t renderStart = micros();
  const float angle = degrees * (PI / 180.0f);
  const int32_t c = lroundf(cosf(angle) * 65536.0f);
  const int32_t s = lroundf(sinf(angle) * 65536.0f);
  // The actual geometric centre of a 240x240 image is (119.5,119.5).
  // Use one centre for both the sampling transformation and circular mask.
  constexpr int32_t mid = 119 * 65536 + 32768;
  constexpr int32_t rad4 = 228 * 228; // original radius 114 px, same as v1
  uint32_t opacity = 256;
  if (fading && FADE_MS > 0) {
    const uint32_t elapsed = millis() - fadeStarted;
    if (elapsed >= FADE_MS) {
      fading = false;
    } else {
      // Smoothstep: ease in and out, no abrupt start/end.
      const float t = (float)elapsed / (float)FADE_MS;
      opacity = (uint32_t)(256.0f * (t * t * (3.0f - 2.0f * t)) + 0.5f);
    }
  }
  for (int y = 0; y < H; ++y) {
    const int32_t dy = y * 65536 - mid;
    const int32_t dx0 = -mid;
    int32_t sx = mid + (int32_t)((((int64_t)c * dx0) + ((int64_t)s * dy)) >> 16);
    int32_t sy = mid + (int32_t)(((-(int64_t)s * dx0) + ((int64_t)c * dy)) >> 16);
    for (int x = 0; x < W; ++x) {
      const int dx2 = 2*x - 239;
      const int dy2 = 2*y - 239;
      uint16_t color = 0;
      if (dx2*dx2 + dy2*dy2 <= rad4) {
        color = smoothSample(cover, sx, sy);
        if (fading) {
          color = blend565(smoothSample(previousCover, sx, sy), color, opacity);
        }
      }
      frame[y*W+x] = color;
      sx += c;
      sy -= s;
    }
  }
  // No spindle or centre dot: the album art is uninterrupted.
  // Draw a complete prepared framebuffer: no fillScreen() between frames.
  statsRenderUs += (uint32_t)(micros() - renderStart);
  pushFrame();
}

void setup() {
  analogReadResolution(12);
  for (int i = 0; i < 3; ++i) {
    pinMode(POT_PINS[i], INPUT);
    analogSetPinAttenuation(POT_PINS[i], ADC_11db);
    pinMode(BTN_PINS[i], INPUT_PULLUP);
  }
  Serial.setRxBufferSize(16384);
  Serial.begin(921600);
  Serial.setTimeout(100);
  SPI.begin(TFT_SCLK, -1, TFT_MOSI, TFT_CS);
  tft.begin();
  tft.setSPISpeed(LCD_SPI_HZ);
  tft.setRotation(0);
  showMessage("AUDIO MIXER", "Starting vinyl...");

  // Allocate all three buffers in PSRAM if enabled in Arduino board settings;
  // fallback to internal heap if enough memory is available.
  cover = (uint16_t*)heap_caps_malloc(PIXELS * sizeof(uint16_t), MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT);
  frame = (uint16_t*)heap_caps_malloc(PIXELS * sizeof(uint16_t), MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT);
  incoming = (uint16_t*)heap_caps_malloc(PIXELS * sizeof(uint16_t), MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT);
  previousCover = (uint16_t*)heap_caps_malloc(PIXELS * sizeof(uint16_t), MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT);
  if (!cover || !frame || !incoming || !previousCover) {
    showMessage("RAM ERROR", "Enable PSRAM: OPI PSRAM");
    Serial.println("ERR_PSRAM");
    return;
  }
  serialTxMutex = xSemaphoreCreateMutex();
  if (!serialTxMutex) {
    showMessage("TASK ERROR", "Cannot create TX lock");
    Serial.println("ERR_TX_LOCK");
    return;
  }
  showMessage("AUDIO MIXER", "Waiting for cover");
  // The default Arduino loop runs on core 1; receive on core 0.
  if (xTaskCreatePinnedToCore(receiverTask, "cover_rx", 6144, nullptr, 2,
                              nullptr, 0) != pdPASS) {
    showMessage("TASK ERROR", "Cannot start receiver");
    sendLine("ERR_RX_TASK");
    return;
  }
  if (xTaskCreatePinnedToCore(controlsTask, "controls", 4096, nullptr, 3,
                              nullptr, 0) != pdPASS) {
    sendLine("ERR_CONTROLS_TASK");
  }
  beginDmaDisplay();
  sendLine("READY");
  statsSince = millis();
}

void loop() {
  if (!cover || !frame || !incoming || !previousCover) { delay(1000); return; }
  portENTER_CRITICAL(&coverMux);
  if (newCoverReady) {
    // Copy old image before releasing incoming to the receiver task.
    // This preserves the prior image even when the next track is uploaded.
    const bool hadPrevious = hasCover;
    if (hadPrevious && FADE_MS > 0) {
      memcpy(previousCover, cover, IMAGE_BYTES);
    }
    uint16_t* previous = cover;
    cover = incoming;
    incoming = previous;
    hasCover = true;
    fading = hadPrevious && FADE_MS > 0;
    fadeStarted = millis();
    newCoverReady = false;
    // Keep rotation angle continuous between tracks.
  }
  portEXIT_CRITICAL(&coverMux);

  if (hasCover && !dmaFault && millis() - lastFrame >= TARGET_FRAME_MS) {
    const float degrees = fmodf(
      (millis() - animationStarted) * (DEGREES_PER_SECOND / 1000.0f), 360.0f
    );
    lastFrame = millis(); // start-to-start pacing, not an extra delay after rendering
    drawVinyl(degrees);
    const uint32_t now = millis();
    if (now - statsSince >= 2000) {
      char line[112];
      const float fps = statsFrames * 1000.0f / (now - statsSince);
      const float renderMs = statsFrames ? statsRenderUs / (1000.0f * statsFrames) : 0;
      const float waitMs = statsFrames ? statsWaitUs / (1000.0f * statsFrames) : 0;
      snprintf(line, sizeof(line), "STAT,DMA=%s,FPS=%.1f,RENDER_MS=%.2f,WAIT_MS=%.2f",
               dmaEnabled ? "ON" : "OFF", fps, renderMs, waitMs);
      sendLine(line);
      statsSince = now;
      statsFrames = 0;
      statsRenderUs = 0;
      statsWaitUs = 0;
    }
  } else {
    delay(1);
  }
}
