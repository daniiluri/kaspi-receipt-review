# Developing with Kaspi Receipt Review

## Local development

Follow the [setup guide](README.md#run-the-sample) on Linux or Windows. Test with a separate Telegram token, a private admin chat, and a separate SQLite file such as `data/dev.db`.

Use `PREVIEW_MODE=true` to run the PDF checks in the admin chat with no queue entries. To test approval and rejection, set `PREVIEW_MODE=false` on the development bot and use a separate Telegram account to submit a receipt. Use `/pending` to reopen the review queue.

Validate the sample settings offline from the project directory.

```bash
.venv/bin/python -m bot.main --check-config
```

```powershell
.\.venv\Scripts\python.exe -m bot.main --check-config
```

Pass `config/content.local.yaml` after `--check-config` to validate private settings. Use `/reload` to apply valid YAML changes in a running bot. Restart the process after changing Python code or environment variables.

## Where to change behavior

| Change | Files |
| --- | --- |
| Receipt rules or messages in English, Russian, and Kazakh | [Sample settings](config/content.yaml) and [validation](bot/config.py) |
| PDF upload, submission, or manual-review routing | [User handlers](bot/handlers/user.py) |
| PDF layout and receipt field extraction | [Verifier](bot/services/kaspi_verifier.py), [OCR runner](bot/services/kaspi_ocr.py), and [image layout parser](bot/services/kaspi_ocr_layout.py) |
| Admin actions and sender notifications | [Review handlers](bot/handlers/admin.py) and [buttons](bot/keyboards.py) |
| Request storage and duplicate receipt locks | [Database](bot/db.py) |
| Polling and router setup | [Entry point](bot/main.py) |

## Extend approval

`cb_approve_request` in [the admin handlers](bot/handlers/admin.py) calls `db.approve_request`. The database accepts the transition from `pending` to `approved` once and records the admin's Telegram ID. Use that successful transition as the starting point for your own workflow. Pass the request's numeric ID to downstream work so retries can be deduplicated there. If your workflow needs automatic retry after a process restart, persist its work before calling an external system.

The bot records the review decision before attempting the Telegram notification. A failed notification can be handled independently of the approval. Confirm the incoming transfer in Kaspi before approving a receipt. PDF recognition and field checks operate on the uploaded document.

If migrating an older deployment, copy the current sample YAML into your private configuration and move any fixed amount into `kaspi.expected_amount_kzt`. Replace the old mode variable with `PREVIEW_MODE`. The database keeps earlier requests and duplicate locks. The storage layer uses the existing SQLite `orders` table and exposes neutral request fields to the bot.

## Tests and data

Install `requirements-dev.txt` in the project's virtual environment and run `python -m pytest -q`. Use the platform commands in [the setup guide](README.md#tests). CI checks Linux and Windows with Python 3.11 and 3.14.

Tests mock Telegram and use temporary SQLite files and synthetic PDFs. Add passing and failing synthetic cases when extending receipt rules. Use a private preview to verify a new image layout with real OCR. Keep tokens, private receipt rules, customer data, and receipts out of Git.
