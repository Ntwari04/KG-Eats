# Email

Off until a mail server is set. Any SMTP server works; the app uses Python's own mail library (`app/mail.py`).

## What is sent

| Email | To whom | When |
|---|---|---|
| Confirmation code | the customer | they tap Confirm email (after an SMS code) |
| Receipt | a confirmed address | a payment succeeds |
| Refund note | a confirmed address | staff record the refund |
| Sign-in code | a confirmed customer address | "Sign in with email instead", and as a copy of the SMS code at each sign-in |
| Staff alerts | `KE_ALERT_EMAIL` | the payment sweep stops or fails, the virus scanner is down, a refund is waiting |

Receipts, refund notes and alerts go from a thread that looks every minute, in the process that runs the sweep
(`KE_SWEEP_EVERY` not 0). A failed email is tried again for up to three days.

Sign-in by email is for customers only. Restaurants, couriers and admins sign in by phone, so whoever gets into
their mailbox cannot get into their account.

## Set it up (PowerShell, in the window that starts the app)

```powershell
$env:KE_SMTP_HOST = "smtp.gmail.com"
```
```powershell
$env:KE_EMAIL_FROM = "you@example.com"
```
```powershell
$env:KE_SMTP_USER = "you@example.com"
```
```powershell
$env:KE_SMTP_PASSWORD = [System.Net.NetworkCredential]::new('', (Read-Host "Mail password" -AsSecureString)).Password
```
```powershell
$env:KE_ALERT_EMAIL = "you@example.com"
```

For Gmail the password is an **app password** (Google account, Security, 2-Step Verification, App passwords), not your
normal one. Never put it in the repository or in chat. `run_demo.py` with no mail server prints the emails in its
terminal. The database needs migration 0037.
