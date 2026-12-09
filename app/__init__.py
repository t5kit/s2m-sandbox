"""Maple Hollow tool library website.

`flask run` finds this package and calls `create_app()`.
"""

import os

from flask import Flask, render_template

from . import auth, db, front_desk, mail, members

DATABASE_FILENAME = "library.sqlite3"


def create_app(test_config=None):
    app = Flask(__name__)
    app.config.from_mapping(
        SECRET_KEY=os.environ.get("SECRET_KEY"),
        # Stripe secret key for power-tool deposits (REQ-012, DEC-003).
        STRIPE_SECRET_KEY=os.environ.get("STRIPE_SECRET_KEY"),
        # Address of the website, for links in emails (REQ-014, Q-027).
        SITE_URL=os.environ.get("SITE_URL", "http://127.0.0.1:5000"),
        # One SQLite database file next to the app (REQ-023).
        DATABASE=os.path.join(app.root_path, DATABASE_FILENAME),
        # SMTP server for delivering emails, from settings (REQ-016).
        **mail.settings_from_env(os.environ),
    )
    if test_config is not None:
        app.config.update(test_config)

    db.init_app(app)
    app.register_blueprint(members.bp)
    app.register_blueprint(auth.bp)
    app.register_blueprint(front_desk.bp)
    with app.app_context():
        db.init_db()

    from . import (
        account_closing,
        deposits,
        loans,
        reminders,
        reservations,
        tools,
        volunteers,
        waiting_list,
    )

    app.register_blueprint(account_closing.bp)
    app.register_blueprint(tools.bp)
    app.register_blueprint(deposits.bp)
    app.register_blueprint(volunteers.bp)
    app.cli.add_command(volunteers.create_coordinator_command)
    app.register_blueprint(reservations.bp)
    app.register_blueprint(waiting_list.bp)
    app.register_blueprint(loans.bp)
    app.cli.add_command(reservations.expire_reservations_command)
    app.cli.add_command(reminders.send_reminders_command)
    app.cli.add_command(mail.send_emails_command)

    @app.get("/")
    def home():
        return render_template("home.html")

    return app
