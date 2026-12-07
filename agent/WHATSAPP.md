# Finny on WhatsApp

Finny can send digests and answer commands on WhatsApp as well as Telegram.
It uses Meta's **WhatsApp Business Cloud API** (Graph API `/{phone-number-id}/messages`
plus a webhook). It does not use the newer Meta Business Agent platform, which is
limited to approved partners.

## What you get

| | Telegram | WhatsApp |
|---|---|---|
| Daily digest / weekly review | ✅ | ✅ when `NOTIFY_CHANNELS` includes `whatsapp` |
| `/today`, `/mtd`, `/last N` | ✅ `telegram_bot.py` | ✅ `whatsapp_bot.py`. The slash is optional, so `today` works |
| How messages arrive | long-polling | webhook (needs a public HTTPS URL) |

## Setup

1. **Create a Meta app.** At developers.facebook.com, create an app of type *Business*
   and add the **WhatsApp** product. It comes with a free test phone number.
2. **Get IDs and a token.**
   - *WhatsApp → API Setup* shows the **Phone number ID**. Use it for `WHATSAPP_PHONE_NUMBER_ID`.
   - The temporary token on that page expires in about 24h. For a lasting token, create a
     **System User** in Business Settings, give it the app with `whatsapp_business_messaging`,
     and generate a token. Use it for `WHATSAPP_ACCESS_TOKEN`.
   - *App settings → Basic → App secret* gives `WHATSAPP_APP_SECRET`.
3. **Add your own number as a recipient.** This is required while using the test number.
   Set `WHATSAPP_TO` to that number as digits only, e.g. `6591234567`.
4. **Run the webhook bot** behind HTTPS (your host's proxy, Cloudflare Tunnel, ngrok…):
   ```bash
   cd agent && python whatsapp_bot.py   # listens on :$WHATSAPP_PORT (default 8080)
   ```
5. **Register the webhook.** In *WhatsApp → Configuration*, set the callback URL to
   `https://<your-host>/webhook` and the verify token to `WHATSAPP_VERIFY_TOKEN`,
   then subscribe to the **messages** field.
6. **Turn on delivery.** Set `NOTIFY_CHANNELS=telegram,whatsapp`, or `whatsapp` on its own.

## The 24-hour window

WhatsApp delivers free-form messages only within **24 hours of your last message to the bot**.
Outside that window, Meta rejects the text (error `131047`), and only pre-approved
*template* messages get through. A scheduled digest can hit this.

- The simple fix is to send the bot any message (e.g. `today`) at least once a day.
- Another option is to create and get approval for a template in WhatsApp Manager
  (e.g. "Your Finny digest is ready. Reply *today* to see it.") and set
  `WHATSAPP_FALLBACK_TEMPLATE` to its name. When the text is rejected, Finny sends the
  template instead. Replying re-opens the window.

Telegram has no such limit.

## Formatting

The LLM still writes Telegram MarkdownV2 (digest) or HTML (weekly review).
`notify.to_whatsapp_format` converts that to WhatsApp's `*bold*` / `_italic_` / `~strike~`
syntax, removes escape backslashes, and turns links into `label (url)`. Messages longer
than 4096 characters are split on line breaks.
