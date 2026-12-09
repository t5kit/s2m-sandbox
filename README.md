# s2m-sandbox

A throwaway test repository for [spec-to-merge](https://github.com/t5kit/spec-to-merge).
Everything in `inbox/` is the fictional sample project from that repository.

## Running the website locally

Requires Python 3.10 or newer.

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/flask run        # http://127.0.0.1:5000/
.venv/bin/pytest           # run the tests
```

The data lives in `app/library.sqlite3`. The app creates it on start, or you
can create it with `flask init-db`. Set the `SECRET_KEY` environment variable
before using features that need sessions.

Power-tool deposits are paid through Stripe Checkout. Set the
`STRIPE_SECRET_KEY` environment variable to the Stripe secret key; without
it, power tools cannot be reserved.

Emails link back to the website. Set the `SITE_URL` environment variable to
the website's address (for example `https://tools.example.org`); it defaults
to `http://127.0.0.1:5000`.

## Scheduled jobs

Run these regularly (for example from cron); each is safe to run repeatedly.

```sh
.venv/bin/flask expire-reservations   # end reservations not picked up within 2 days
.venv/bin/flask send-emails           # deliver produced emails through SMTP
```

`flask send-emails` reads the SMTP server from these environment variables
(never put them in the repository):

| Variable | Meaning |
|---|---|
| `SMTP_HOST` | SMTP server host name (required) |
| `SMTP_PORT` | Port; default 587 for `starttls`, 465 for `ssl`, 25 for `none` |
| `SMTP_USERNAME` | Login name; leave unset to send without logging in |
| `SMTP_PASSWORD` | Login password |
| `SMTP_SENDER` | Sender address of the emails (required) |
| `SMTP_SECURITY` | `starttls` (default), `ssl` or `none` |

Emails that could not be delivered are tried again on the next run.
