# Kaspi Receipt Review for Telegram

**English** · [Русский](README.ru.md) · [Қазақша](README.kk.md)

A reusable Telegram utility for collecting Kaspi receipt PDFs and routing them to admins for review. An admin makes the decision and the bot reports it to the sender. Developers can add their own actions after approval. [Developer guide](CONTRIBUTING.md)

## Run the sample

Run the bot locally on Windows or Linux with Python 3.11 or newer. People can use the bot from any device that supports Telegram while the bot process is running and its host is online.

Run the setup commands from the root of a fresh checkout.

### Linux

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
install -m 600 .env.example .env
```

For image-based receipt checking on Debian or Ubuntu, install the local OCR tools. The Docker image includes these packages.

```bash
sudo apt install poppler-utils tesseract-ocr tesseract-ocr-eng tesseract-ocr-rus
```

### Windows PowerShell

```powershell
py -3 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
Copy-Item .env.example .env
```

To read image-based receipts on Windows x64, install and update MSYS2, then run the following command in its **UCRT64** terminal. The Python bot itself runs in PowerShell. [Install MSYS2](https://www.msys2.org/) · [Update MSYS2](https://www.msys2.org/docs/updating/)

```bash
pacman -S --needed mingw-w64-ucrt-x86_64-poppler mingw-w64-ucrt-x86_64-tesseract-ocr \
    mingw-w64-ucrt-x86_64-tesseract-data-eng mingw-w64-ucrt-x86_64-tesseract-data-rus
```

In the PowerShell window you’ll use to start the bot, set the tool and language model paths. Adjust these paths if you installed MSYS2 somewhere else. The last command should list `eng` and `rus`.

```powershell
$env:Path = "C:\msys64\ucrt64\bin;$env:Path"
$env:TESSDATA_PREFIX = 'C:\msys64\ucrt64\share\tessdata'
Get-Command pdftoppm, tesseract
tesseract --list-langs
```

### Configure and start

Set `BOT_TOKEN` in `.env` to your bot token from `@BotFather`. Set `ADMIN_IDS` to the numeric Telegram chat IDs that should receive review requests, separated by commas. Use a private admin account for preview.

- **Linux** · `.venv/bin/python -m bot.main`
- **Windows** · `.\.venv\Scripts\python.exe -m bot.main`

Send `/start` in the bot's private chat to select a language. Use `/lang` to change it later. The default `PREVIEW_MODE=true` lets a configured admin test a PDF in a private chat. Tap **Check receipt PDF** or attach a PDF directly. Preview reports the result in that chat.

To link an admin by username, set `ADMIN_USERNAME`, leave `ADMIN_IDS` empty, and send `/start` from that private account while in preview. The bot stores its numeric ID. For live review, set `PREVIEW_MODE=false` and restart. Members of a configured admin group can view receipts and make decisions.

## Review a receipt

1. The sender shares a PDF from the Kaspi.kz app. The bot checks its format, transfer status, amount, timestamp, and receipt number. It also checks for duplicates by receipt number and the file's SHA-256 hash.
2. The bot queues a passing receipt and forwards it to the admins. For a recognized PDF that fails another check, the sender can tap **Request manual review** to forward the same file with the check result.
3. Before approving, the admin confirms the incoming transfer in Kaspi. Choose **Approve** and **Confirm approval**, or choose **Reject** and supply a reason. The bot records the decision in SQLite and sends the result to the original chat. Use `/pending` to reopen the queue.

Uploads are limited to 10 MiB. Text PDFs are read directly. For image-only PDFs, local OCR supports the one-page Russian Kaspi transfer layout.

## Configure the checks

Copy the [sample settings](config/content.yaml) to `config/content.local.yaml` and set `CONFIG_PATH=config/content.local.yaml` in `.env`. Use `kaspi.expected_amount_kzt` for an exact amount in tenge or leave it `null` to accept any positive amount. Set `kaspi.expected_recipient` to the name printed on the receipt if you want to check the recipient. `kaspi.max_receipt_age_hours` defaults to 24.

Edit the localized messages and use `/reload` in an admin chat to apply changes. Validate the YAML offline with `python -m bot.main --check-config config/content.local.yaml` from the project's Python environment.

Submitted requests and receipt identifiers persist in SQLite at `data/bot.db`. Use one polling process per bot token and database. Git ignores `.env`, `config/*.local.yaml`, and `data/`.

## Deployment

### Docker Compose

Configure `.env` as above. Create the data directory with `install -d -m 700 data` on Linux or `New-Item -ItemType Directory -Force -Path data` in PowerShell. Start the container from the project directory.

```sh
docker compose up -d --build
```

Compose mounts `./data` for SQLite and `./config` for receipt settings. Run `docker compose up -d` after changing `.env`.

### systemd on Linux

The optional [user service](kaspi-receipt-review.service) assumes the project is in `~/projects/kaspi-receipt-review`. Adjust the service paths for another location. Install it in `~/.config/systemd/user/`, then run `systemctl --user daemon-reload` and `systemctl --user enable --now kaspi-receipt-review.service`.

## Tests

The tests use temporary SQLite databases, mocked Telegram calls, and generated PDFs. The fixtures use Segoe UI or Arial on Windows. On Debian or Ubuntu, install `fonts-dejavu-core`. Use the commands for your platform.

```bash
.venv/bin/python -m pip install -r requirements-dev.txt
.venv/bin/python -m pytest -q
```

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\.venv\Scripts\python.exe -m pytest -q
```

## License

[MIT](LICENSE)
