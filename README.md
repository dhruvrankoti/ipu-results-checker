# GGSIPU Sem 6 Result Checker

Logs into examweb.ggsipu.ac.in, solves the captcha with Gemini, checks if
semester 6 results have appeared, emails you if so, then stops for good.

## How it works

1. Fetches the login page to get a session cookie.
2. Fetches the captcha image (same session).
3. Sends the captcha image to Gemini, gets back the text.
4. Replicates the site's client-side hashing exactly:
   `base64(sha256(password + captcha_text))` — this is what `crypt.js`
   does in the browser, so we do the same thing server-side.
5. Submits the login form.
6. If login succeeds, fetches `studenthome.jsp` and checks the `#euno`
   dropdown for `<option value="6">`.
7. If found: sends you an email, writes a `STOPPED` file, and exits.
   If not found: sleeps `CHECK_INTERVAL_MINUTES` and tries again.

If a login attempt fails (bad captcha guess, etc.) it just logs it and
retries next cycle — no special handling needed since Gemini won't nail
the captcha every time.

## Required environment variables

| Variable | Description |
|---|---|
| `GGSIPU_USERNAME` | Your exam portal username |
| `GGSIPU_PASSWORD` | Your exam portal password, plaintext (hashed at runtime, never sent raw) |
| `GEMINI_API_KEY` | From https://aistudio.google.com/apikey (free tier) |
| `SMTP_EMAIL` | Gmail address to send the notification from |
| `SMTP_APP_PASSWORD` | Gmail **app password**, not your real Gmail password (see below) |
| `NOTIFY_EMAIL` | (optional) where the alert goes, defaults to `SMTP_EMAIL` |
| `CHECK_INTERVAL_MINUTES` | (optional) default `20` |

### Getting a Gmail app password

Your real Gmail password won't work for SMTP. You need an "app password":
1. Turn on 2-Step Verification on your Google account if not already on.
2. Go to https://myaccount.google.com/apppasswords
3. Generate one for "Mail", copy the 16-character code, use that as `SMTP_APP_PASSWORD`.

## Running locally

```bash
pip install -r requirements.txt

export GGSIPU_USERNAME="your_username"
export GGSIPU_PASSWORD="your_password"
export GEMINI_API_KEY="your_gemini_key"
export SMTP_EMAIL="youremail@gmail.com"
export SMTP_APP_PASSWORD="your_16_char_app_password"
export CHECK_INTERVAL_MINUTES="20"

python checker.py
```

## Deploying on Render (as a Background Worker, not a Web Service)

This script has no HTTP server, so use Render's **Background Worker**
type, not "Web Service" — a Web Service expects to bind to a port and
Render will consider it unhealthy/crash-loop it if it doesn't.

1. Push this folder to a GitHub repo.
2. On Render: New -> Background Worker.
3. Connect the repo.
4. Build command: `pip install -r requirements.txt`
5. Start command: `python checker.py`
6. Add all the environment variables above under the "Environment" tab
   (use Render's secret env vars, don't commit them to the repo).
7. Deploy.

A background worker on Render's free tier runs continuously and isn't
subject to the "spins down after inactivity" behavior that free **web**
services have — that spin-down is specifically about lack of incoming
HTTP requests, which doesn't apply here.

## Stopping it for good

The script writes a `STOPPED` file next to itself after it successfully
finds the result and emails you, and refuses to run again if that file
exists. But on Render, if the process just calls `sys.exit`/`return`,
depending on your plan Render may attempt to restart the worker process.
The `STOPPED` file check at startup guards against that (it'll immediately
exit again on restart), but the cleanest way to *fully* stop consuming
Render resources is to manually suspend/delete the service from the
Render dashboard once you get the email.

## Notes / limitations

- Captcha solving isn't guaranteed every time. Gemini will sometimes
  misread distorted captchas. That's fine — it just costs you one wasted
  cycle, not a crash. Keep the interval reasonable (15-30 min) so you're
  not hammering their server on every miss.
- If GGSIPU changes their HTML structure (field names, the `#euno`
  element, etc.), this script will need updating to match. The `#euno`
  check in particular is brittle by nature — it depends on the site never
  renaming that element.
- Don't drop the interval below a few minutes. Repeated automated logins
  in short intervals risk your account or IP getting rate-limited/blocked.