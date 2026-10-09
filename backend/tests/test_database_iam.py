from pathlib import Path

from app.config import Settings, _rds_client
from app.database import _make_engine

HOST = "db.example.us-east-1.rds.amazonaws.com"
IAM = dict(db_iam_auth=True, db_user="leavedesk_app", db_host=HOST, db_port=3306, db_name="leavedesk")


def test_iam_url_has_no_password():
    assert Settings(**IAM).resolved_database_url() == f"mysql+pymysql://leavedesk_app@{HOST}:3306/leavedesk?charset=utf8mb4"


def test_iam_login_uses_a_fresh_token_over_tls(monkeypatch):
    # Tokens are signed locally, so dummy credentials are enough and nothing calls AWS.
    for var in ("AWS_PROFILE", "AWS_SESSION_TOKEN"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "AKIDEXAMPLE")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "secret")
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    _rds_client.cache_clear()
    try:
        settings = Settings(**IAM)
        engine = _make_engine(settings)
        cparams: dict = {}
        engine.dialect.dispatch.do_connect(engine.dialect, None, [], cparams)
        assert cparams["password"].startswith(f"{HOST}:3306/?Action=connect")
        assert "DBUser=leavedesk_app" in cparams["password"]
        assert cparams["ssl"] == {"ca": settings.db_ssl_ca}
        assert "BEGIN CERTIFICATE" in Path(settings.db_ssl_ca).read_text()
    finally:
        _rds_client.cache_clear()
