"""
GGSIPU exam result checker.

Logs into examweb.ggsipu.ac.in, solves the login captcha using Gemini vision,
checks the student home page for a semester 6 result option, and emails
on success. Loops on a fixed interval until it finds the result or is
stopped manually.

Required environment variables:
    GGSIPU_USERNAME       - your exam portal username
    GGSIPU_PASSWORD       - your exam portal password (plaintext, hashed at runtime)
    GROQ_API_KEY           - Groq API key (console.groq.com/keys, free tier)
    SMTP_EMAIL             - gmail address to send FROM (and also send TO, by default)
    SMTP_APP_PASSWORD      - gmail app password (not your normal password)
    NOTIFY_EMAIL          - (optional) where to send the alert, defaults to SMTP_EMAIL
    CHECK_INTERVAL_MINUTES - (optional) default 20
"""

import os
import sys
import time
import base64
import hashlib
import smtplib
import logging
from email.mime.text import MIMEText

import requests
from bs4 import BeautifulSoup

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
)
log = logging.getLogger("ggsipu_checker")

BASE_URL = "https://examweb.ggsipu.ac.in/web"
LOGIN_PAGE_URL = f"{BASE_URL}/login.jsp"
LOGIN_ACTION_URL = f"{BASE_URL}/Login"
CAPTCHA_URL = f"{BASE_URL}/CaptchaServlet"
STUDENT_HOME_URL = f"{BASE_URL}/student/studenthome.jsp"

STOP_FLAG_FILE = os.path.join(os.path.dirname(__file__), "STOPPED")

SEM6_OPTION_VALUE = "6"


def get_env(name, required=True, default=None):
    val = os.environ.get(name, default)
    if required and not val:
        log.error("Missing required environment variable: %s", name)
        sys.exit(1)
    return val


GROQ_API_URL = "https://api.groq.com/openai/v1/chat/completions"
GROQ_VISION_MODEL = "meta-llama/llama-4-scout-17b-16e-instruct"


def solve_captcha_with_groq(image_bytes: bytes, api_key: str) -> str:
    """Send the captcha image to Groq's vision model and return the predicted text."""
    b64_image = base64.b64encode(image_bytes).decode("utf-8")

    prompt = (
        "This is a distorted CAPTCHA image containing a short alphanumeric code. "
        "Read the exact characters shown, ignoring background noise or lines. "
        "Respond with ONLY the code itself, no explanation, no punctuation, "
        "no leading/trailing spaces, preserving exact case."
    )

    payload = {
        "model": GROQ_VISION_MODEL,
        "messages": [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": prompt},
                    {
                        "type": "image_url",
                        "image_url": {"url": f"data:image/png;base64,{b64_image}"},
                    },
                ],
            }
        ],
        "temperature": 0,
        "max_completion_tokens": 20,
    }

    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }

    resp = requests.post(GROQ_API_URL, headers=headers, json=payload, timeout=30)
    resp.raise_for_status()
    data = resp.json()

    text = data["choices"][0]["message"]["content"].strip()
    # Defensive cleanup in case the model adds stray formatting.
    text = text.replace("`", "").replace('"', "").replace("'", "").strip()
    return text


def hash_password(password: str, captcha_text: str) -> str:
    """
    Replicates crypt.js hashPassword():
        combined = password + captcha
        digest = SHA-256(combined)
        result = base64(raw digest bytes)
    """
    combined = (password + captcha_text).encode("utf-8")
    digest = hashlib.sha256(combined).digest()
    return base64.b64encode(digest).decode("utf-8")


def attempt_login(session: requests.Session, username: str, password: str, api_key: str):
    """
    Returns True if login succeeded (and we're sitting on studenthome.jsp),
    False if this attempt failed (bad captcha guess, wrong creds, etc.)
    Raises on unexpected/network errors so the caller can decide to retry later.
    """
    # Fresh session state each attempt - hit the login page first to get cookies.
    session.get(LOGIN_PAGE_URL, timeout=30)

    cache_bust = str(int(time.time() * 1000))
    captcha_resp = session.get(CAPTCHA_URL, params={"_": cache_bust}, timeout=30)
    captcha_resp.raise_for_status()
    captcha_bytes = captcha_resp.content

    captcha_text = solve_captcha_with_groq(captcha_bytes, api_key)
    log.info("Groq read captcha as: %r", captcha_text)

    if not captcha_text:
        log.warning("Empty captcha guess, skipping this attempt.")
        return False

    hashed_pw = hash_password(password, captcha_text)

    form_data = {
        "username": username,
        "passwd": hashed_pw,
        "captcha": captcha_text,
    }

    login_resp = session.post(LOGIN_ACTION_URL, data=form_data, timeout=30, allow_redirects=True)
    login_resp.raise_for_status()

    # Heuristic: successful login should land us on / redirect us towards studenthome.jsp
    # or at least not show the login form again.
    if "loginForm" in login_resp.text or "login.jsp" in login_resp.url:
        log.info("Login attempt failed (still on login page). Likely bad captcha or creds.")
        return False

    log.info("Login appears successful.")
    return True


def check_sem6_result(session: requests.Session) -> bool:
    """
    Fetches studenthome.jsp and checks whether the #euno select element
    has an <option value="6">, which indicates semester 6 results exist.
    """
    resp = session.get(STUDENT_HOME_URL, timeout=30)
    resp.raise_for_status()

    soup = BeautifulSoup(resp.text, "html.parser")
    euno = soup.find(id="euno")

    if euno is None:
        log.warning("Could not find #euno element on studenthome.jsp - page structure may have changed.")
        return False

    options = euno.find_all("option")
    values = [opt.get("value") for opt in options]
    log.info("Found #euno option values: %s", values)

    return SEM6_OPTION_VALUE in values


def send_email_notification(smtp_email: str, smtp_app_password: str, notify_email: str):
    subject = "GGSIPU: Semester 6 result is out!"
    body = (
        "Heads up - the GGSIPU exam portal now shows a Semester 6 result option "
        "on your student home page.\n\n"
        "Log in and check: " + LOGIN_PAGE_URL + "\n\n"
        "(This checker script has now stopped itself.)"
    )

    msg = MIMEText(body)
    msg["Subject"] = subject
    msg["From"] = smtp_email
    msg["To"] = notify_email

    with smtplib.SMTP_SSL("smtp.gmail.com", 465) as server:
        server.login(smtp_email, smtp_app_password)
        server.sendmail(smtp_email, [notify_email], msg.as_string())

    log.info("Notification email sent to %s", notify_email)


def main():
    username = get_env("GGSIPU_USERNAME")
    password = get_env("GGSIPU_PASSWORD")
    groq_api_key = get_env("GROQ_API_KEY")
    smtp_email = get_env("SMTP_EMAIL")
    smtp_app_password = get_env("SMTP_APP_PASSWORD")
    notify_email = get_env("NOTIFY_EMAIL", required=False, default=smtp_email)
    interval_minutes = float(get_env("CHECK_INTERVAL_MINUTES", required=False, default="20"))

    if os.path.exists(STOP_FLAG_FILE):
        log.info("STOPPED flag file present. Not running. Delete it to re-enable.")
        return

    log.info("Starting GGSIPU sem 6 result checker. Interval: %s minutes.", interval_minutes)

    while True:
        try:
            session = requests.Session()
            session.headers.update({
                "User-Agent": "Mozilla/5.0 (compatible; ResultChecker/1.0)"
            })

            logged_in = attempt_login(session, username, password, groq_api_key)

            if logged_in:
                result_available = check_sem6_result(session)
                if result_available:
                    log.info("Semester 6 result is available! Sending email and stopping.")
                    send_email_notification(smtp_email, smtp_app_password, notify_email)
                    with open(STOP_FLAG_FILE, "w") as f:
                        f.write("Stopped after finding sem 6 result.\n")
                    log.info("Done. Script will not run again (STOPPED flag written).")
                    return
                else:
                    log.info("No sem 6 result yet. Will check again later.")
                    # DELETE THIS LATER
                    send_email_notification(smtp_email, smtp_app_password, notify_email)
            else:
                log.info("Login attempt failed this cycle. Will retry later.")

        except requests.RequestException as e:
            log.warning("Network/request error this cycle: %s", e)
        except Exception as e:
            log.exception("Unexpected error this cycle: %s", e)

        log.info("Sleeping for %s minutes...", interval_minutes)
        time.sleep(interval_minutes * 60)


if __name__ == "__main__":
    main()