# s2m-sandbox

A throwaway test repository for [spec-to-merge](https://github.com/t5kit/spec-to-merge).
Everything in `inbox/` is the fictional sample project from that repository.

## Running the website locally

Requires Python 3.10 or newer.

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/flask run        # http://127.0.0.1:5000/
.venv/bin/python -m pytest # run the tests
```

The data lives in `app/library.sqlite3`. The app creates it on start, or you
can create it with `flask init-db`. Set the `SECRET_KEY` environment variable
before using features that need sessions.
