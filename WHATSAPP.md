# Finny on WhatsApp

Finny can talk to you on WhatsApp as well as Telegram. It uses Meta's **WhatsApp Business Cloud API**
(Graph API `/{phone-number-id}/messages` plus a webhook). It does not use the newer Meta Business Agent
platform, which is limited to approved partners. Manny stays on Telegram.

## What works on WhatsApp

- **Everything you can say to Finny on Telegram.** `agent/whatsapp_bot.py` passes each message to the
  same `dispatch()` the Telegram bot uses: questions, budgets, "split with …", "tag X as Y", and
  `/today`, `/mtd`, `/last N`, `/digest`, `/weekly`, `/scan`, `/runway`, `/waste`, `/budget` and
  `/dashboard`. The slash is optional, so `today` or `last 5` work too.
- **Voice notes.** Record a question ("how much did I spend on Friday?", "how much more can I
  spend this month?") and Finny transcribes it with Whisper on Groq (`agent/voice.py`), shows you
  what it heard, then answers it like a typed message. Needs `GROQ_API_KEY`; voice replies to a
  transaction notification work too.
- **Replying to a transaction notification** to split it or tag it. This needs the
  `whatsapp_messages` table from `supabase_whatsapp.sql`.
- **Finny's own messages**: transaction pings, money in, nudges, the daily digest and the weekly
  review. They go to every channel in `NOTIFY_CHANNELS`, and the switches on the Finny bot page apply
  to WhatsApp too.

Your messages to the bot work on WhatsApp whatever `NOTIFY_CHANNELS` says. That setting only
controls where Finny's own messages go.

## Setup

1. **Create a Meta app.** At developers.facebook.com, create an app of type *Business* and add
   the **WhatsApp** product. It comes with a free test number.
2. **Collect the IDs and secrets:**
   - *WhatsApp → API Setup* → **Phone number ID** → `WHATSAPP_PHONE_NUMBER_ID`
   - Business Settings → System users → generate a token with `whatsapp_business_messaging`
     → `WHATSAPP_ACCESS_TOKEN`. The token on the API Setup page expires in about 24 hours.
   - *App settings → Basic → App secret* → `WHATSAPP_APP_SECRET`
   - Make up any string for `WHATSAPP_VERIFY_TOKEN`.
   - Your own number, digits only, goes in `WHATSAPP_TO`. While you use the test number, add it
     as a recipient on the API Setup page.
3. **Create the reply table.** Run `supabase_whatsapp.sql` in the Supabase SQL Editor.
4. **Set the secrets on Fly and deploy:**
   ```bash
   fly secrets set WHATSAPP_ACCESS_TOKEN=… WHATSAPP_PHONE_NUMBER_ID=… WHATSAPP_TO=… \
     WHATSAPP_VERIFY_TOKEN=… WHATSAPP_APP_SECRET=… NOTIFY_CHANNELS=telegram,whatsapp
   fly deploy
   ```
   supervisord now starts `whatsapp_bot.py` on port 8080, which is the app's existing
   `http_service`. Until the WhatsApp secrets are set, it only answers `/health`.
5. **Register the webhook.** In *WhatsApp → Configuration*, set the callback URL to
   `https://finny-agent.fly.dev/webhook` and the verify token to the same `WHATSAPP_VERIFY_TOKEN`.
   Then subscribe to the **messages** field.
6. Send the bot `today` to check it works.

## The 24-hour window

WhatsApp only delivers ordinary messages within **24 hours of your last message to the bot**.
Outside that window Meta rejects them (error `131047`) and only pre-approved *template* messages get
through. This can block transaction pings and the morning digest.

- The simple fix is to message the bot at least once a day.
- Alternatively, get a template approved in WhatsApp Manager (e.g. "You have new Finny updates. Reply
  *today* to see them.") and set `WHATSAPP_FALLBACK_TEMPLATE` to its name. When a message is
  rejected, Finny sends the template instead, and replying re-opens the window.

Telegram has no such limit, so running both (`NOTIFY_CHANNELS=telegram,whatsapp`) is the safe setup.

## Formatting

The digest and weekly review are written in Telegram HTML. `notify.to_whatsapp_format` turns
`<b>`/`<i>`/`<s>`/`<code>` into WhatsApp's `*bold*` / `_italic_` / `~strike~` / ```` ``` ````,
turns links into `label (url)`, and splits anything over 4096 characters on line breaks.
