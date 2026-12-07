# Technical notes for the website

*From the volunteer who looks after the library's computer. Fictional.*

- The website is written in **Python 3.10 or newer** with **Flask**.
- Data is stored in **SQLite** (one database file next to the app). Use the
  `sqlite3` module from the standard library, no ORM.
- Pages are rendered on the server with Flask's Jinja templates. Plain HTML
  and CSS, no JavaScript framework.
- Tests use **pytest** and Flask's test client.
- Python dependencies go in `requirements.txt`.
- The volunteer will set up hosting later; for now it only has to run on a
  laptop with `flask run`.
