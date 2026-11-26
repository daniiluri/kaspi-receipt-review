# Telegram-бот для проверки чеков Kaspi

[English](README.md) · **Русский** · [Қазақша](README.kk.md)

Бот принимает PDF-чеки Kaspi и отправляет их администраторам на проверку. Администратор принимает решение, а бот сообщает результат отправителю. Разработчики могут добавить действия, которые нужны их компании после подтверждения. [Руководство разработчика на английском](CONTRIBUTING.md)

## Запуск примера

Бота можно запустить на своём компьютере с Windows или Linux и Python 3.11 или новее. Покупатели могут открыть бота на любом устройстве с Telegram, пока процесс бота работает и компьютер подключён к интернету.

Выполните команды в корневом каталоге новой копии проекта.

### Linux

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
install -m 600 .env.example .env
```

Для проверки чеков, сохранённых как изображения, установите инструменты локального распознавания текста в Debian или Ubuntu. В образ Docker эти пакеты уже включены.

```bash
sudo apt install poppler-utils tesseract-ocr tesseract-ocr-eng tesseract-ocr-rus
```

### Windows PowerShell

```powershell
py -3 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
Copy-Item .env.example .env
```

Для чтения чеков, сохранённых как изображения, на Windows x64 установите и обновите MSYS2. Затем выполните эту команду в терминале **UCRT64**. Сам бот запускается в PowerShell. [Установка MSYS2](https://www.msys2.org/) · [Обновление MSYS2](https://www.msys2.org/docs/updating/)

```bash
pacman -S --needed mingw-w64-ucrt-x86_64-poppler mingw-w64-ucrt-x86_64-tesseract-ocr \
    mingw-w64-ucrt-x86_64-tesseract-data-eng mingw-w64-ucrt-x86_64-tesseract-data-rus
```

В окне PowerShell, из которого будете запускать бота, укажите пути к инструментам и языковым моделям. Если MSYS2 установлен в другой папке, измените пути. Последняя команда должна показать `eng` и `rus`.

```powershell
$env:Path = "C:\msys64\ucrt64\bin;$env:Path"
$env:TESSDATA_PREFIX = 'C:\msys64\ucrt64\share\tessdata'
Get-Command pdftoppm, tesseract
tesseract --list-langs
```

### Настройка и запуск

Запишите токен от `@BotFather` в переменную `BOT_TOKEN` файла `.env`. Укажите в `ADMIN_IDS` числовые ID чатов администраторов через запятую. Для тестирования используйте личный аккаунт администратора.

- **Linux** · `.venv/bin/python -m bot.main`
- **Windows** · `.\.venv\Scripts\python.exe -m bot.main`

Отправьте `/start` в личном чате с ботом, чтобы выбрать язык. Позже его можно сменить командой `/lang`. При `PREVIEW_MODE=true` администратор может проверить чек в своём чате. Нажмите **Проверить PDF** или прикрепите файл сразу. Результат появится в том же чате.

Чтобы привязать администратора по имени пользователя, задайте `ADMIN_USERNAME`, оставьте `ADMIN_IDS` пустым и отправьте `/start` с этого аккаунта в тестовом режиме. Бот сохранит числовой ID. Для приёма заявок задайте `PREVIEW_MODE=false` и перезапустите бота. Участники указанной группы администраторов могут просматривать чеки и принимать решения.

## Проверка чека

1. Отправитель прикрепляет PDF-чек из приложения Kaspi.kz. Бот проверяет формат, статус перевода, сумму, дату, время и номер чека. Для поиска дубликатов бот использует номер чека и SHA-256 файла.
2. Если чек прошёл проверку, бот добавляет его в очередь и отправляет администраторам. Если формат распознан, но одна из проверок не пройдена, кнопка **Отправить на ручную проверку** передаст администраторам тот же файл с результатом проверки.
3. Администратор проверяет поступление денег в Kaspi. Кнопки **Approve** и **Confirm approval** подтверждают заявку. Кнопка **Reject** позволяет отказать и указать причину. Бот записывает решение в SQLite и отправляет результат в исходный чат. Очередь доступна по команде `/pending`.

Максимальный размер файла — 10 МиБ. Бот читает текст из PDF напрямую. Для PDF с изображениями работает локальное распознавание одностраничных русскоязычных чеков Kaspi о переводе.

## Правила проверки

Скопируйте [пример настроек](config/content.yaml) в `config/content.local.yaml` и укажите `CONFIG_PATH=config/content.local.yaml` в `.env`. В `kaspi.expected_amount_kzt` можно указать точную сумму в тенге. Значение `null` допускает любую положительную сумму. Для сверки получателя укажите в `kaspi.expected_recipient` его имя в том виде, в каком оно напечатано в чеке. По умолчанию `kaspi.max_receipt_age_hours` равно 24.

Отредактируйте сообщения и отправьте `/reload` в чате администратора, чтобы применить изменения. YAML можно проверить без запуска бота командой `python -m bot.main --check-config config/content.local.yaml` в окружении проекта.

Заявки и идентификаторы чеков сохраняются в базе SQLite `data/bot.db`. Используйте один процесс получения обновлений для каждого токена и базы. Git игнорирует `.env`, `config/*.local.yaml` и `data/`.

## Развёртывание

### Docker Compose

Настройте `.env`, как описано выше. Создайте папку данных командой `install -d -m 700 data` в Linux или `New-Item -ItemType Directory -Force -Path data` в PowerShell. Запустите контейнер из корня проекта.

```sh
docker compose up -d --build
```

Compose подключает `./data` для базы SQLite и `./config` для настроек. После изменений в `.env` выполните `docker compose up -d`.

### systemd в Linux

[Пользовательская служба systemd](kaspi-receipt-review.service) рассчитана на размещение проекта в `~/projects/kaspi-receipt-review`. Если проект находится в другом месте, измените пути в файле службы. Установите его в `~/.config/systemd/user/` и выполните `systemctl --user daemon-reload`, затем `systemctl --user enable --now kaspi-receipt-review.service`.

## Тесты

Тесты используют временные базы SQLite, имитируют вызовы Telegram и создают PDF-файлы для проверки. В Windows тесты используют Segoe UI или Arial. Для Debian и Ubuntu установите пакет `fonts-dejavu-core`. Выполните команды для своей системы.

```bash
.venv/bin/python -m pip install -r requirements-dev.txt
.venv/bin/python -m pytest -q
```

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\.venv\Scripts\python.exe -m pytest -q
```

## Лицензия

[MIT](LICENSE)
