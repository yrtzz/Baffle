# AudioMeter Cloud — v1.0.0 (исходники для первой облачной сборки)

Прошивку ESP32 не меняем: оставляем протестированную DMA-версию, USB-UART, COV3 и 921600 бод. Это отдельная версия приложения Windows.

## Что внутри

- app/ — текущий AudioMeter с кнопкой проверки обновлений, проверкой при запуске установленной версии, сохранением настроек в LocalAppData, подбором COM-порта и опциональным автозапуском Windows.
- bootstrap/ — небольшой GUI-установщик/лаунчер на C# (.NET Framework 4.8). Не требует Python у покупателя. Использует системный .NET Framework 4.8 (обычно уже установлен в Windows 10/11).
- tools/ — настройка облака, сборка EXE и ZIP, подписание манифеста.
- .github/workflows/release.yml — сборка, выпуск GitHub Release и опциональная автоматическая публикация Firebase.
- hosting/ — только маленький подписанный манифест обновления и служебная страница; ZIP хранится на GitHub.
- tests/ — тесты подписи, конфигурации порта и прежнего COV3.

**Облако пока НЕ подключено.** cloud-config.json намеренно содержит пустые значения. Нельзя собирать распространяемый EXE до настройки проекта и ключа. На данном этапе нужен проект Firebase и публичный репозиторий с бинарными релизами. Исходники можно хранить приватно.

## 1. Проверить приложение локально (без облака)

На Windows, в папке app:
```powershell
python -m pip install -r requirements.txt
python gui.py
```
Как раньше: выберите COM3 (или текущий порт), нажмите Connect. Включайте физическую громкость вручную. В режиме исходников облачные обновления и автозапуск отключены. Для переноса ваших прежних назначений регуляторов скопируйте старый app/config.json в эту папку.

## 2. Один раз настроить облако

1. Создайте Firebase-проект, включите **Hosting** (не Storage, не App Hosting). Spark подходит, карта не нужна.
2. Создайте публичный GitHub-репозиторий для релизов, например `ваш-логин/AudioMeter-Releases`. Инициализируйте README. Если хотите сохранить код приватным, создайте отдельный приватный репозиторий исходников; GitHub Actions в нём опубликует только EXE/ZIP в публичный release-репозиторий.
3. Поставьте Python 3.12, .NET SDK 8 (для сборки), Node.js/Firebase CLI (для ручного деплоя). Покупателю эти средства не нужны.
4. Из корневой папки проекта:
```powershell
python -m pip install cryptography
python tools/configure.py --repo ВАШ_ЛОГИН/AudioMeter-Releases --firebase ВАШ_FIREBASE_PROJECT_ID
```
Скрипт создаст RSA-ключ в домашней папке `.audiometer-signing/release-private.pem`, публичный ключ встроит в cloud-config.json, а Firebase ID — в .firebaserc. **Приватный PEM нельзя публиковать, отправлять в чат или добавлять в Git.** Сделайте защищённую резервную копию. Старые установщики доверяют этому ключу и URL, поэтому сохраняйте их между релизами.

## 3. Первый выпуск (GitHub Actions)

Загрузите исходники в свой репозиторий, включая .github, .gitignore, .firebaserc и cloud-config.json (но не приватный ключ). В Settings → Secrets and variables → Actions создайте:
- AUDIOMETER_SIGNING_KEY_B64: содержимое приватного ключа в Base64. На своём ПК выполните следующий код, вставьте секрет непосредственно в GitHub, не в чат:
```powershell
[Convert]::ToBase64String([IO.File]::ReadAllBytes("$HOME/.audiometer-signing/release-private.pem")) | Set-Clipboard
```
- RELEASE_GH_TOKEN: только если исходники и релизы в РАЗНЫХ репозиториях. Fine-grained token с Contents: Read and write, ограниченный публичным release-репозиторием. Если один и тот же репозиторий, встроенный GITHUB_TOKEN используется автоматически.

В Actions → Build and publish AudioMeter → Run workflow: укажите версию 1.0.0 и описание. Windows-runner соберёт установщик и приложение со всеми зависимостями, запустит тесты и опубликует два файла в GitHub Releases. Скачайте артефакт `signed-firebase-hosting` из успешного workflow, распакуйте и из его корневой папки выполните:
```powershell
npx firebase-tools login
npx firebase-tools deploy --only hosting
```
Артефакт содержит hosting/, firebase.json и .firebaserc. Проверьте, что URL из cloud-config.json открывает подписанный JSON. Публикуйте только после успешного выпуска ZIP. Начиная с 1.0.1 повторяйте с новым номером — не перезаписывайте старый релиз.

Опционально: вместо ручного Firebase deploy добавьте GitHub Actions secret FIREBASE_SERVICE_ACCOUNT (JSON сервисного аккаунта с ограниченными правами Firebase Hosting), а в Actions Variables добавьте AUTO_DEPLOY_FIREBASE=true. Workflow будет публиковать манифест после успешной публикации релиза. Для первой проверки рекомендуется ручная публикация.

## 4. Локальная сборка вместо CI

```powershell
python -m pip install -r requirements-build.txt
python tools/build_release.py 1.0.0
python tools/make_manifest.py 1.0.0 --notes "Первая версия"
```
Загрузите dist/AudioMeterSetup.exe и dist/AudioMeter-1.0.0-win-x64.zip в GitHub Release с тегом v1.0.0. Затем выполните Firebase deploy из корня проекта. Подпись манифеста делает скрипт, а не GitHub/Firebase. Для коммерческого распространения позже отдельно подпишите Windows EXE сертификатом Authenticode: это не та же подпись, что у манифеста. Без сертификата возможен SmartScreen; не отключайте защиту.

## 5. Для покупателя

Один раз скачивает AudioMeterSetup.exe из релиза, запускает и подтверждает установку. Дальше лаунчер скачивает ZIP, проверяет RSA-подпись манифеста, размер и SHA-256 пакета, распаковывает в отдельную папку версии и создаёт ярлык. Программа настраивается и работает без облака. При выходе 1.0.1 в приложении появится кнопка Update to 1.0.1; обновление запускает тот же установщик. При успешной установке приложение перезапустится; при ошибке останется старая версия. Настройки (включая автозапуск) остаются. Старый код с локальной config.json можно вручную перенести в %LocalAppData%\AudioMeter\data\config.json после первой установки (закройте программу перед копированием).

Расположение:
- %LocalAppData%\AudioMeter\AudioMeterSetup.exe — стабильный лаунчер
- %LocalAppData%\AudioMeter\versions\1.0.0\AudioMeter.exe — приложение
- %LocalAppData%\AudioMeter\current.txt — текущая версия
- %LocalAppData%\AudioMeter\previous.txt — предыдущая версия (оставлена для ручного восстановления)
- %LocalAppData%\AudioMeter\data\ — пользовательские настройки, лог и последнее подключённое устройство

Для ручного отката: закройте приложение и установщик, проверьте существование предыдущей папки, скопируйте содержимое previous.txt в current.txt, затем откройте ярлык. Автоматической очистки старых версий пока нет.

## Каталог экранов

В **Screens → My Screens** импортируются локальные файлы и скачанные экраны. В **Community** гости видят опубликованные работы и могут скачивать их без входа. При публикации требуется аккаунт с подтверждённой почтой. Каждый аккаунт может отправить одну работу на рассмотрение за раз.

Настройка сервиса для владельца проекта:

1. В Firebase Console откройте **Authentication**, нажмите **Get started** и включите **Email/Password** в разделе **Sign-in method**.
2. Укажите адрес Realtime Database и публичный Web API key в `app/community_config.json`. Команда `firebase deploy --only database` публикует правила доступа. Ключ сервисного аккаунта приложению не нужен.
3. Чтобы открыть вкладку **Screens → Moderation** для нужного аккаунта, задайте `moderators/UID = true` в Firebase Console под аккаунтом владельца базы. Укажите UID из раздела **Authentication → Users**. Пользователь может одобрять и отклонять заявки после входа с подтверждённой почтой.
4. Для модерации из терминала войдите в Firebase CLI под аккаунтом оператора. `python tools/moderate_screens.py pending` показывает очередь. `python tools/moderate_screens.py review UID` сохраняет файл для просмотра. После проверки `python tools/moderate_screens.py approve UID` публикует экран, а `python tools/moderate_screens.py reject UID` удаляет заявку.

## Проверка

Запуск тестов: `python -m unittest discover -s tests -v` из корня. В Linux проверены 8 тестов и синтаксис Python. Windows EXE, Windows Forms, служба звука, winrt/PyInstaller и полный процесс установки требуют первой сборки и прогона на Windows; C# self-test автоматически запускается на Windows-runner. Нет активных Firebase/GitHub-ресурсов, пока не пройдена настройка. Проверить первой установкой 1.0.0, затем выпустить 1.0.1, проверить отмену, перезапуск, настройки, COV3 и офлайн-запуск. Не прошивать ESP32 заново.
