# Baffle

**Настольный аудиоконтроллер для Windows с тремя ручками, кнопками и круглым экраном.**

Baffle объединяет физическое устройство на ESP32-S3, прошивку и приложение для Windows. Ручками можно регулировать звук системы, отдельных программ или активного окна. Кнопки управляют воспроизведением, а на круглом экране вращается обложка текущего трека. Вместо обложки можно вывести свою картинку или GIF.

[Скачать Baffle для Windows](https://github.com/yrtzz/Baffle/releases/latest/download/AudioMeterSetup.exe) · [Что нового в 1.1.0](https://github.com/yrtzz/Baffle/releases/tag/v1.1.0) · [Все релизы](https://github.com/yrtzz/Baffle/releases)

## Как это работает

- **Три ручки громкости.** Назначьте каждой ручке системную громкость, конкретную программу или активное приложение. После подключения громкость системы и назначенных программ плавно подстраивается под положения ручек. При повороте она меняется сразу после подтверждения движения.
- **Три кнопки воспроизведения.** Предыдущий трек, воспроизведение или пауза, следующий трек. Одновременное нажатие **Previous + Next** переключает экран между обложкой и последней выбранной картинкой или GIF.
- **Круглый дисплей.** Обложка трека вращается как виниловая пластинка. Картинки и GIF передаются на устройство по USB. Карточка **Now playing** в приложении продолжает показывать музыку, пока включён свой экран.
- **Свои экраны и Community.** Импортируйте локальные файлы или скачивайте работы других пользователей. Для загрузки в общий каталог нужны подтверждённая почта и одобрение модератора. Baffle сохраняет вход с помощью защиты Windows.
- **Работа в фоне.** При повороте ручки поверх других окон ненадолго появляются индикаторы громкости. Автозапуск и сворачивание в трей при закрытии настраиваются в **Settings**.

## Установка и первый запуск

1. Запустите [AudioMeterSetup.exe](https://github.com/yrtzz/Baffle/releases/latest/download/AudioMeterSetup.exe) на Windows 10/11 x64.
2. Подключите контроллер по USB и нажмите **Connect**. При необходимости выберите порт в **Settings → Controller port**. Baffle запомнит устройство и будет подключаться к нему автоматически.
3. Назначьте ручки во вкладке **Mixer**. Чтобы добавить свой экран, откройте **Screens → My Screens → Import files**.
4. Для обновления используйте **Settings → Check updates**. История версий доступна во вкладке **Patch Notes**.

Для импорта поддерживаются PNG, JPEG, WebP, BMP, TIFF, ICO и GIF. Лимит GIF — 5 МиБ. Для показа GIF на устройстве нужна прошивка с поддержкой USB-анимаций.

## Устройство и прошивка

| Компонент | Характеристики |
| --- | --- |
| Микроконтроллер | ESP32-S3 N16R8 · 16 МБ flash и 8 МБ PSRAM |
| Дисплей | Круглый GC9A01A · 1,28″ · 240 × 240 · SPI |
| Управление | Три потенциометра B10K и три кнопки |
| Связь с ПК | USB-UART, 921 600 бод |

<details>
<summary>Распиновка прототипа</summary>

| Сигнал | GPIO |
| --- | --- |
| Дисплей SCLK / MOSI | 12 / 11 |
| Дисплей CS / DC / RST | 10 / 9 / 8 |
| Потенциометры 1 / 2 / 3 | 1 / 2 / 4 |
| Previous / Play–Pause / Next | 5 / 6 / 7 |

</details>

[Прошивка](firmware/spotify_vinyl/spotify_vinyl.ino) написана на C++ для Arduino ESP32. Для отрисовки используются RGB565, PSRAM и SPI DMA с буферизацией кадров. Отдельные задачи FreeRTOS обслуживают приём изображений и опрос органов управления. В приложении отдельный поток чтения COM-порта принимает команды ручек и кнопок во время передачи обложек.

## Разработка

| Папка | Назначение |
| --- | --- |
| [firmware/spotify_vinyl](firmware/spotify_vinyl) | Прошивка ESP32-S3 |
| [app](app) | Микшер на Python и CustomTkinter, Core Audio и медиасеансы Windows |
| [bootstrap](bootstrap) | Установка, обновление и запуск приложения на .NET Framework 4.8 |
| [tools](tools) | Сборка, выпуск и модерация каталога экранов |
| [tests](tests) | Тесты ручек, USB-протокола, каталога и выпуска |

Запуск из корня репозитория на Windows.

```powershell
python -m pip install -r app/requirements.txt
python app/gui.py
python -m unittest discover -s tests -v
```

Настройки установленного Baffle находятся в `%LocalAppData%\AudioMeter\data`. При запуске из исходников настройки сохраняются в папке `app`.

<details>
<summary>Сборка, публикация и модерация</summary>

- [GitHub Actions](.github/workflows/release.yml) запускает тесты, собирает установщик и ZIP и публикует релиз. Для локальной сборки установите Python 3.12, .NET SDK 8 и зависимости из `requirements-build.txt`, затем выполните `python tools/build_release.py X.Y.Z`.
- Канал обновлений использует подписанный манифест на Firebase Hosting. После публикации файлов релиза разверните артефакт `signed-firebase-hosting` командой `firebase deploy --only hosting`. При настроенных `AUTO_DEPLOY_FIREBASE` и `FIREBASE_SERVICE_ACCOUNT` workflow делает это автоматически. Секрет подписи `AUDIOMETER_SIGNING_KEY_B64` хранится в GitHub Actions.
- Для развёртывания нового экземпляра сервиса используйте [tools/configure.py](tools/configure.py). Каталогу нужны Firebase Authentication с Email/Password, Realtime Database с [правилами доступа](database.rules.json) и публичные параметры в [app/community_config.json](app/community_config.json).
- Запись `moderators/<UID> = true` в базе открывает вкладку **Screens → Moderation** для соответствующего аккаунта. Для работы с очередью из терминала есть [tools/moderate_screens.py](tools/moderate_screens.py).

</details>
