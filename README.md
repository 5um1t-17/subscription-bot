# Telegram Subscription Bot

A Telegram bot for selling and managing access to private groups and channels. Users can browse premium and free groups, choose plans, build a cart, submit payment screenshots, and receive individual join links after payment approval.

## Features

- Premium subscriptions, free groups, timed trials, and fixed-price offers
- Cart checkout with administrator review of payment screenshots
- Individual invite links for approved subscribers
- Subscription status, expiry reminders, and cart follow-ups
- Force Join checks with support for private-channel join requests
- Admin controls for channels, plans, offers, subscribers, broadcasts, and button styles
- Channel availability checks at startup and every six hours
- Backup chat replacement with active subscriptions moved to the new chat and join links sent to affected subscribers
- Regular sans-serif Unicode lettering for outgoing bot messages, consistent with the button labels

The availability check confirms whether the bot can access a configured chat. Telegram does not provide a definitive signal that distinguishes a Telegram-wide ban from a deleted chat or the bot being removed.

## Project layout

- `bot.py` contains Telegram handlers, bot workflows, the health endpoint, and scheduled jobs.
- `main/config.py` reads environment variables and admin IDs.
- `main/database.py` creates the MongoDB client and collection references.
- `main/ui.py` styles inline keyboard labels and button styles.
- `requirements.txt` lists the Python dependencies.

Keep the `main` folder beside `bot.py` in every deployment.

## Configuration

Use `.env.example` as the list of required settings. The application reads environment variables directly and does not load a `.env` file automatically. Keep credentials out of source control.

| Variable | Purpose |
| --- | --- |
| `BOT_TOKEN` | Token created through BotFather |
| `MONGO_URI` | MongoDB connection string |
| `ADMIN_ID` | Primary administrator's Telegram user ID |
| `ADMIN_IDS` | Optional comma-separated list of additional trusted administrators |
| `UPI_ID` | Optional payment account shown during checkout |
| `CONTACT_USERNAME` | Optional Telegram username used for Contact Admin links, without the `@` |

`ADMIN_IDS` grants full administrator access. Add only trusted users. Keep `ADMIN_ID` stable so channel ownership and admin notifications remain consistent.

The database is named `sub_management`. Collections are created and indexed by the bot during startup. Restrict MongoDB network access to the deployment host where possible.

## Run locally

Use Python 3.10 or newer.

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
$env:BOT_TOKEN = "your-bot-token"
$env:MONGO_URI = "your-mongodb-connection-string"
$env:ADMIN_ID = "your-telegram-user-id"
python bot.py
```

Set optional values such as `ADMIN_IDS`, `UPI_ID`, and `CONTACT_USERNAME` in the same PowerShell session when needed.

The bot starts Telegram polling and serves a health page at `http://127.0.0.1:5000/` by default. The health page reports polling status, the last update received, and the last command.

## Deploy on Render

Create a Render web service for this repository, set the start command to `python bot.py`, and add the required environment variables under the service's Environment settings. Render provides the `PORT` value used by the health endpoint.

Run one active polling instance for a bot token. Multiple active instances can compete for Telegram updates.

## Admin workflow

- Use `/add` to register a group or channel and configure plans.
- Use `/channels` to manage channels, plans, previews, availability, and backup IDs.
- Use `/bundles` to create and manage fixed-price offers.
- Use `/forcejoin` to configure required group or channel membership.
- Use `/pending` to review payment screenshots. A successful approval activates the subscription and sends the user a Join button.
- Use `/broadcast` to send a message now or schedule it for later.
- Use `/stats`, `/users`, and `/approved_payments` to review subscriptions and sales.

When the bot cannot access a managed chat, it alerts the administrator and affected active or lifetime subscribers. The administrator can use **Add Backup** and send the new numeric Telegram chat ID beginning with `-100`. The bot must be an administrator in the backup chat and have permission to invite users. The bot verifies access and invite-link creation before switching the channel to the backup.

Outgoing text uses the same regular sans-serif Unicode letter style as button labels. Links, slash commands, code, and compact superscript tags are kept intact. Telegram renders these Unicode characters using the recipient's Telegram app.

## Checks

Compile the bot and shared modules before deployment.

```powershell
python -m py_compile bot.py main/config.py main/database.py main/ui.py
git diff --check
```
