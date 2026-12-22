#include <Arduino.h>
#include <SPI.h>
#include <WiFi.h>
#include <Adafruit_GFX.h>
#include <Adafruit_GC9A01A.h>
#include <math.h>
#include "esp_heap_caps.h"
#include <freertos/semphr.h>
#include <driver/spi_master.h>
#include <esp_idf_version.h>
#include <esp_random.h>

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
  uint32_t announced = millis() - 2000;
  for (;;) {
    sendControlsIfNeeded();
    if (millis() - announced >= 2000) {
      sendLine("CAP,ANMUSB1");
      sendLine("CAP,ANMUSB2");
      sendLine("CAP,ANMCACHE1");
      announced = millis();
    }
    vTaskDelay(pdMS_TO_TICKS(5) ? pdMS_TO_TICKS(5) : 1);
  }
}

constexpr int W = 240;
constexpr int H = 240;
constexpr int PIXELS = W * H;
constexpr uint8_t LCD_ROTATION = 2; // Panel is mounted upside down.
constexpr int COMPACT_SIDE = 120;
constexpr size_t COMPACT_IMAGE_BYTES = COMPACT_SIDE * COMPACT_SIDE * sizeof(uint16_t);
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
constexpr uint8_t MAX_ANIMATION_FRAMES = 24;
constexpr uint8_t MAX_COMPACT_FRAMES = 96;
constexpr uint32_t MAX_ANIMATION_MS = 6000;
constexpr uint16_t ANIMATION_PORT = 40404;
struct WifiSettings {
  char ssid[33];
  char password[65];
};
QueueHandle_t wifiSettingsQueue = nullptr;
uint8_t* pendingAnimation = nullptr;
bool pendingAnimationCompact = false;
uint32_t pendingAnimationSize = 0;
uint32_t pendingAnimationCrc = 0;
uint32_t cachedAnimationSize = 0;
uint32_t cachedAnimationCrc = 0;
bool resumeCachedAnimation = false;

static uint16_t readLe16(const uint8_t* bytes) {
  return (uint16_t)bytes[0] | ((uint16_t)bytes[1] << 8);
}

static uint32_t readLe32(const uint8_t* bytes) {
  return (uint32_t)bytes[0] | ((uint32_t)bytes[1] << 8) |
         ((uint32_t)bytes[2] << 16) | ((uint32_t)bytes[3] << 24);
}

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

static bool animationSizeValid(uint32_t size, bool compact) {
  const size_t bytes = compact ? COMPACT_IMAGE_BYTES : IMAGE_BYTES;
  const uint16_t maxFrames = compact ? MAX_COMPACT_FRAMES : MAX_ANIMATION_FRAMES;
  return size >= bytes + 4 && size <= 2 + maxFrames * (2 + bytes);
}

static bool acceptAnimation(uint8_t* clip, uint32_t size, uint32_t crc, bool compact) {
  if (crc32_bytes(clip, size) != crc) return false;
  const size_t bytes = compact ? COMPACT_IMAGE_BYTES : IMAGE_BYTES;
  const uint16_t maxFrames = compact ? MAX_COMPACT_FRAMES : MAX_ANIMATION_FRAMES;
  const uint16_t count = readLe16(clip);
  if (!count || count > maxFrames || size != 2 + count * (2 + bytes)) return false;
  uint32_t duration = 0;
  for (uint16_t i = 0; i < count; ++i) {
    const uint16_t frameMs = readLe16(clip + 2 + 2 * i);
    if (frameMs < 50) return false;
    duration += frameMs;
  }
  if (duration > MAX_ANIMATION_MS) return false;
  portENTER_CRITICAL(&coverMux);
  uint8_t* oldPending = pendingAnimation;
  pendingAnimation = clip;
  pendingAnimationCompact = compact;
  pendingAnimationSize = size;
  pendingAnimationCrc = crc;
  portEXIT_CRITICAL(&coverMux);
  heap_caps_free(oldPending);
  return true;
}

static void receiveUsbAnimation(bool compact) {
  uint8_t header[8];
  if (!receiveExactly(header, sizeof(header))) { sendLine("ERR_ANIMATION_HEADER"); return; }
  const uint32_t size = readLe32(header);
  if (!animationSizeValid(size, compact)) { sendLine("ERR_ANIMATION_LENGTH"); return; }
  uint8_t* clip = (uint8_t*)heap_caps_malloc(size, MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT);
  if (!clip) {
    uint8_t discard[1024];
    for (size_t offset = 0; offset < size;) {
      const size_t count = min(sizeof(discard), (size_t)size - offset);
      if (!receiveExactly(discard, count)) { sendLine("ERR_ANIMATION_TIMEOUT"); return; }
      offset += count;
    }
    sendLine("ERR_ANIMATION_MEMORY");
    return;
  }
  if (!receiveExactly(clip, size) || !acceptAnimation(clip, size, readLe32(header + 4), compact)) {
    heap_caps_free(clip);
    sendLine("ERR_ANIMATION_DATA");
    return;
  }
  for (;;) {
    portENTER_CRITICAL(&coverMux);
    const bool waiting = pendingAnimation == clip;
    portEXIT_CRITICAL(&coverMux);
    if (!waiting) break;
    vTaskDelay(1);
  }
  sendLine("OK");
}

void receiverTask(void*) {
  uint8_t magic[4] = {0, 0, 0, 0};
  for (;;) {
    int byteRead = Serial.read();
    if (byteRead < 0) { vTaskDelay(1); continue; }
    magic[0] = magic[1]; magic[1] = magic[2];
    magic[2] = magic[3]; magic[3] = (uint8_t)byteRead;
    if (memcmp(magic, "GON1", 4) == 0) {
      memset(magic, 0, sizeof(magic));
      uint8_t key[8];
      if (!receiveExactly(key, sizeof(key))) { sendLine("ERR_ANIMATION_HEADER"); continue; }
      const uint32_t size = readLe32(key);
      const uint32_t crc = readLe32(key + 4);
      portENTER_CRITICAL(&coverMux);
      const bool found = size > 0 && size == cachedAnimationSize && crc == cachedAnimationCrc &&
                         pendingAnimation == nullptr;
      if (found) resumeCachedAnimation = true;
      portEXIT_CRITICAL(&coverMux);
      sendLine(found ? "OK" : "ERR_NO_ANIMATION");
      continue;
    }
    if (memcmp(magic, "GIF1", 4) == 0 || memcmp(magic, "GIF2", 4) == 0) {
      const bool compact = magic[3] == '2';
      memset(magic, 0, sizeof(magic));
      receiveUsbAnimation(compact);
      continue;
    }
    if (memcmp(magic, "WIF1", 4) == 0) {
      memset(magic, 0, sizeof(magic));
      uint8_t lengths[2];
      WifiSettings settings = {};
      if (!receiveExactly(lengths, sizeof(lengths)) || lengths[0] == 0 ||
          lengths[0] > 32 || lengths[1] > 64 ||
          !receiveExactly((uint8_t*)settings.ssid, lengths[0]) ||
          !receiveExactly((uint8_t*)settings.password, lengths[1])) {
        sendLine("ERR_WIFI_SETTINGS");
      } else if (wifiSettingsQueue) {
        xQueueOverwrite(wifiSettingsQueue, &settings);
        sendLine("OK");
      } else {
        sendLine("ERR_WIFI_UNAVAILABLE");
      }
      continue;
    }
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

static bool receiveNetwork(WiFiClient& client, uint8_t* data, size_t size, uint32_t started) {
  uint32_t lastByte = millis();
  size_t received = 0;
  while (received < size && millis() - started < 15000 && millis() - lastByte < 2000) {
    const int available = client.available();
    if (available > 0) {
      const int count = client.read(data + received, min((size_t)available, size - received));
      if (count > 0) {
        received += count;
        lastByte = millis();
      }
    } else {
      if (!client.connected()) break;
      vTaskDelay(1);
    }
  }
  return received == size;
}

static bool receiveAnimation(WiFiClient& client, const uint8_t* token) {
  const uint32_t started = millis();
  uint8_t header[28];
  if (!receiveNetwork(client, header, sizeof(header), started) ||
      memcmp(header, "ANM1", 4) != 0 || memcmp(header + 4, token, 16) != 0) return false;
  const uint32_t size = readLe32(header + 20);
  if (!animationSizeValid(size, false)) return false;

  uint8_t* clip = (uint8_t*)heap_caps_malloc(size, MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT);
  if (!clip) return false;
  if (!receiveNetwork(client, clip, size, started) || !acceptAnimation(clip, size, readLe32(header + 24), false)) {
    heap_caps_free(clip);
    return false;
  }
  return true;
}

void wifiAnimationTask(void*) {
  WiFiServer server(ANIMATION_PORT);
  WifiSettings settings;
  uint8_t token[16];
  char onlineLine[64] = {};
  bool connecting = false;
  bool online = false;
  uint32_t started = 0;
  uint32_t announced = millis() - 2000;
  for (;;) {
    if (millis() - announced >= 2000) {
      sendLine("CAP,ANM1");
      if (online) sendLine(onlineLine);
      announced = millis();
    }
    if (xQueueReceive(wifiSettingsQueue, &settings, 0) == pdTRUE) {
      if (online) server.end();
      WiFi.persistent(false);
      WiFi.mode(WIFI_STA);
      WiFi.disconnect();
      WiFi.begin(settings.ssid, settings.password);
      memset(&settings, 0, sizeof(settings));
      online = false;
      connecting = true;
      started = millis();
    }
    if (connecting && WiFi.status() == WL_CONNECTED) {
      esp_fill_random(token, sizeof(token));
      char hexToken[33];
      for (size_t i = 0; i < sizeof(token); ++i) {
        snprintf(hexToken + i * 2, 3, "%02x", token[i]);
      }
      server.begin();
      snprintf(onlineLine, sizeof(onlineLine), "WIFI,%s,%s", WiFi.localIP().toString().c_str(), hexToken);
      sendLine(onlineLine);
      online = true;
      connecting = false;
    } else if (connecting && millis() - started > 15000) {
      WiFi.mode(WIFI_OFF);
      connecting = false;
      sendLine("WIFI,FAILED");
    }
    if (online) {
      if (WiFi.status() != WL_CONNECTED) {
        server.end();
        WiFi.mode(WIFI_OFF);
        online = false;
        sendLine("WIFI,FAILED");
      } else {
        WiFiClient client = server.available();
        if (client) {
          client.print(receiveAnimation(client, token) ? "OK\n" : "ERR\n");
          client.stop();
        }
      }
    }
    vTaskDelay(pdMS_TO_TICKS(10) ? pdMS_TO_TICKS(10) : 1);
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
  tft.setRotation(LCD_ROTATION);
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
  tft.setRotation(LCD_ROTATION);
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
  wifiSettingsQueue = xQueueCreate(1, sizeof(WifiSettings));
  if (wifiSettingsQueue && xTaskCreatePinnedToCore(wifiAnimationTask, "wifi_animation", 6144, nullptr, 1,
                                                  nullptr, 0) != pdPASS) {
    vQueueDelete(wifiSettingsQueue);
    wifiSettingsQueue = nullptr;
  }
  sendLine("READY");
  statsSince = millis();
}

void loop() {
  if (!cover || !frame || !incoming || !previousCover) { delay(1000); return; }
  static uint8_t* animation = nullptr;
  static bool animationCompact = false;
  static bool animationPlaying = false;
  static uint16_t animationIndex = 0;
  static uint32_t nextAnimationFrame = 0;
  uint8_t* previousAnimation = nullptr;
  portENTER_CRITICAL(&coverMux);
  if (pendingAnimation) {
    previousAnimation = animation;
    animation = pendingAnimation;
    animationCompact = pendingAnimationCompact;
    cachedAnimationSize = pendingAnimationSize;
    cachedAnimationCrc = pendingAnimationCrc;
    pendingAnimation = nullptr;
    animationPlaying = true;
    animationIndex = 0;
    nextAnimationFrame = millis();
  }
  if (newCoverReady) {
    animationPlaying = false;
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
  if (resumeCachedAnimation) {
    resumeCachedAnimation = false;
    animationPlaying = animation != nullptr;
    animationIndex = 0;
    nextAnimationFrame = millis();
  }
  portEXIT_CRITICAL(&coverMux);
  heap_caps_free(previousAnimation);
  if (animationPlaying) {
    const uint32_t now = millis();
    if (!dmaFault && (int32_t)(now - nextAnimationFrame) >= 0) {
      const uint16_t count = readLe16(animation);
      const uint8_t* pixels = animation + 2 + 2 * count;
      if (now - nextAnimationFrame > MAX_ANIMATION_MS) nextAnimationFrame = now;
      uint16_t due;
      do {
        due = animationIndex;
        nextAnimationFrame += readLe16(animation + 2 + 2 * due);
        animationIndex = (animationIndex + 1) % count;
      } while ((int32_t)(now - nextAnimationFrame) >= 0);
      if (animationCompact) {
        const uint16_t* small = reinterpret_cast<const uint16_t*>(pixels + COMPACT_IMAGE_BYTES * due);
        for (int y = 0; y < COMPACT_SIDE; ++y) {
          uint16_t* row = frame + 2 * y * W;
          for (int x = 0; x < COMPACT_SIDE; ++x) {
            row[2 * x] = row[2 * x + 1] = *small++;
          }
          memcpy(row + W, row, W * sizeof(uint16_t));
        }
      } else {
        memcpy(frame, pixels + IMAGE_BYTES * due, IMAGE_BYTES);
      }
      pushFrame();
    } else {
      delay(1);
    }
    return;
  }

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
