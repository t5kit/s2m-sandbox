"""Tests for U-001: the Flask app skeleton (REQ-022, REQ-023, REQ-024, REQ-025)."""

import ast
import configparser
import os
import re
import sqlite3
import subprocess
import sys
from pathlib import Path

import flask
from flask import template_rendered
from flask.cli import ScriptInfo
from flask.testing import FlaskClient

import app.db as app_db
from app import create_app
from app.db import get_db, init_db

PROJECT_ROOT = Path(__file__).resolve().parent.parent
APP_DIR = PROJECT_ROOT / "app"

ORM_NAMES = {"sqlalchemy", "flask_sqlalchemy", "peewee", "pony", "django",
             "sqlmodel", "tortoise", "ormar", "mongoengine", "sqlobject"}
JS_FRAMEWORK_PATTERN = re.compile(
    r"react|vue|angular|svelte|jquery|alpine|htmx|ember|backbone|preact|solid-js",
    re.IGNORECASE,
)


def _requirement_names():
    names = []
    for line in (PROJECT_ROOT / "requirements.txt").read_text().splitlines():
        line = line.split("#", 1)[0].strip()
        if line:
            names.append(re.split(r"[<>=!~\[;\s]", line, maxsplit=1)[0].lower().replace("-", "_"))
    return names


def _imported_top_level_modules():
    modules = set()
    for path in APP_DIR.rglob("*.py"):
        tree = ast.parse(path.read_text(), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                modules.update(a.name.split(".")[0] for a in node.names)
            elif isinstance(node, ast.ImportFrom) and node.level == 0:
                modules.add(node.module.split(".")[0])
    return modules


def _project_files():
    for path in PROJECT_ROOT.rglob("*"):
        parts = path.relative_to(PROJECT_ROOT).parts
        if parts[0] in {".git", ".venv", ".pytest_cache"} or "__pycache__" in parts:
            continue
        if path.is_file():
            yield path


# REQ-022: The app runs on Python 3.10 and uses Flask.
def test_req022_runs_on_python_310_and_uses_flask(app):
    assert sys.version_info >= (3, 10)
    assert isinstance(app, flask.Flask)


# REQ-022: All Python dependencies are listed in requirements.txt.
def test_req022_all_dependencies_listed_in_requirements(client):
    names = _requirement_names()
    assert "flask" in names
    assert "pytest" in names
    stdlib = sys.stdlib_module_names
    third_party = {
        m for m in _imported_top_level_modules()
        if m not in stdlib and m != "app"
    }
    # Flask's own dependencies (click, werkzeug, jinja2...) come with Flask.
    flask_deps = {"click", "werkzeug", "jinja2", "markupsafe", "itsdangerous", "blinker"}
    assert third_party - flask_deps <= set(names)


# REQ-022: After installing requirements.txt, `flask run` starts the website.
def test_req022_flask_cli_discovers_the_app(monkeypatch, tmp_path):
    """`flask run` without FLASK_APP finds the app from the project root."""
    monkeypatch.delenv("FLASK_APP", raising=False)
    monkeypatch.chdir(PROJECT_ROOT)
    # Skip creating tables so the real database file is not touched.
    monkeypatch.setattr(app_db, "init_db", lambda: None)
    loaded = ScriptInfo().load_app()
    assert isinstance(loaded, flask.Flask)
    assert loaded.import_name == "app"
    loaded.config["DATABASE"] = str(tmp_path / "cli.sqlite3")
    response = loaded.test_client().get("/")
    assert response.status_code == 200


# REQ-023: Data is stored in one SQLite database file located next to the app.
def test_req023_default_database_is_one_file_next_to_the_app(monkeypatch):
    # Skip creating tables so the real database file is not touched.
    monkeypatch.setattr(app_db, "init_db", lambda: None)
    default_app = create_app()
    db_file = Path(default_app.config["DATABASE"])
    assert db_file == APP_DIR / "library.sqlite3"


def test_req023_data_persists_in_the_sqlite_file(app, db_path):
    with app.app_context():
        conn = get_db()
        assert isinstance(conn, sqlite3.Connection)
        conn.execute("CREATE TABLE probe (value TEXT)")
        conn.execute("INSERT INTO probe VALUES ('kept')")
        conn.commit()
    assert os.path.isfile(db_path)
    with sqlite3.connect(db_path) as conn:
        assert conn.execute("SELECT value FROM probe").fetchall() == [("kept",)]


def test_req023_init_db_can_run_repeatedly(app):
    with app.app_context():
        init_db()
        init_db()


def test_req023_init_db_cli_command(app):
    result = app.test_cli_runner().invoke(args=["init-db"])
    assert result.exit_code == 0
    assert "Initialized" in result.output


# REQ-023: sqlite3 is used and no ORM is listed or imported.
def test_req023_uses_sqlite3_and_no_orm():
    imported = _imported_top_level_modules()
    assert "sqlite3" in imported
    assert not (imported & ORM_NAMES)
    assert not (set(_requirement_names()) & ORM_NAMES)


# REQ-024: Every page is produced by a Jinja template rendered by Flask.
def test_req024_every_page_is_rendered_from_a_jinja_template(app, client):
    page_rules = [
        r for r in app.url_map.iter_rules()
        if "GET" in r.methods and not r.arguments and r.endpoint != "static"
    ]
    assert page_rules, "the app has at least one page"
    for rule in page_rules:
        rendered = []

        def record(sender, template, context, **extra):
            rendered.append(template.name)

        template_rendered.connect(record, app)
        try:
            response = client.get(rule.rule)
        finally:
            template_rendered.disconnect(record, app)
        assert response.status_code == 200, rule.rule
        assert response.mimetype == "text/html"
        assert rendered, f"{rule.rule} was not rendered from a template"


def test_req024_home_page_uses_base_template(app, client):
    rendered = []

    def record(sender, template, context, **extra):
        rendered.append(template.name)

    template_rendered.connect(record, app)
    try:
        response = client.get("/")
    finally:
        template_rendered.disconnect(record, app)
    assert rendered == ["home.html"]
    body = response.get_data(as_text=True)
    assert "<!doctype html>" in body.lower()
    assert "style.css" in body
    assert client.get("/static/style.css").status_code == 200


# REQ-024: No JavaScript framework is included in the project or its pages.
def test_req024_no_javascript_framework_in_project():
    for path in _project_files():
        assert path.suffix not in {".js", ".jsx", ".ts", ".tsx", ".vue", ".svelte"}, path
        assert path.name not in {"package.json", "node_modules"}, path
    for template in (APP_DIR / "templates").rglob("*.html"):
        text = template.read_text()
        assert "<script" not in text.lower(), template
        assert not JS_FRAMEWORK_PATTERN.search(text), template


def test_req024_no_javascript_framework_in_pages(client):
    body = client.get("/").get_data(as_text=True)
    assert "<script" not in body.lower()


# REQ-025: Running pytest from the project root runs the test suite.
def test_req025_pytest_config_in_project_root_points_at_tests():
    config = configparser.ConfigParser()
    config.read(PROJECT_ROOT / "pytest.ini")
    assert config.get("pytest", "testpaths").split() == ["tests"]
    assert "." in config.get("pytest", "pythonpath").split()
    assert Path(__file__).parent == PROJECT_ROOT / "tests"


def test_req025_bare_pytest_from_project_root_collects_the_suite():
    """The `pytest` console script, not `python -m pytest`, can import the app."""
    pytest_script = Path(sys.executable).parent / "pytest"
    assert pytest_script.is_file()
    env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
    result = subprocess.run(
        [str(pytest_script), "--collect-only", "-q", "-p", "no:cacheprovider"],
        cwd=PROJECT_ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "test_skeleton.py::test_req025_web_tests_use_flask_test_client" in result.stdout


# REQ-025: Tests of web behavior use Flask's test client.
def test_req025_web_tests_use_flask_test_client(client):
    assert isinstance(client, FlaskClient)
    assert client.get("/").status_code == 200
