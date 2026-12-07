import json
import threading
import urllib.error
import urllib.request

import numpy as np
import pandas as pd
import pytest

import app
import prognos
from test_prognos import _raw


@pytest.fixture
def the_app(tmp_path, monkeypatch):
    monkeypatch.setattr(prognos, "DATA", tmp_path / "data")
    monkeypatch.setattr(prognos, "COMPANY_FILE", tmp_path / "data" / "fredagspriser.csv")
    monkeypatch.setattr(prognos, "OUTPUT", tmp_path / "output")
    monkeypatch.setattr(prognos, "PREEM_CACHE", tmp_path / "data" / "preem_cache")
    monkeypatch.setattr(prognos, "fetch_preem_cached",
                        lambda force=False, today=None: (_raw(), {}, "2026-12-07 10:00", None))
    return app.App(today=pd.Timestamp("2026-12-07"))


def test_spara_och_lista(the_app, tmp_path):
    res = the_app.spara_vecka({"fredag": "2026-07-03", "priser": {"Diesel B0": "10 000,50", "HVO100": ""}})
    week = res["veckor"][0]
    assert week["fredag"] == "2026-07-03" and week["vecka_fran"] == "2026-07-06"
    assert week["priser"]["Diesel B0"] == 10000.5 and week["priser"]["HVO100"] is None
    assert (tmp_path / "output" / "rapport.html").exists()


def test_spara_ersatter_vecka(the_app):
    the_app.spara_vecka({"fredag": "2026-07-03", "priser": {"Diesel B0": "10000"}})
    res = the_app.spara_vecka({"fredag": "2026-07-03", "priser": {"Diesel B0": "10200"}})
    assert len(res["veckor"]) == 1 and res["veckor"][0]["priser"]["Diesel B0"] == 10200


@pytest.mark.parametrize("fredag,pris", [("2026-07-04", "10000"), ("2026-07-03", "abc"),
                                         ("2026-07-03", "50"), ("2026-07-03", "200000"), ("2026-07-03", "")])
def test_ogiltig_inmatning(the_app, tmp_path, fredag, pris):
    with pytest.raises(ValueError):
        the_app.spara_vecka({"fredag": fredag, "priser": {"Diesel B0": pris}})
    assert not (tmp_path / "data" / "fredagspriser.csv").exists()


def test_ta_bort(the_app):
    the_app.spara_vecka({"fredag": "2026-07-03", "priser": {"Diesel B0": "10000"}})
    the_app.spara_vecka({"fredag": "2026-07-10", "priser": {"Diesel B0": "10100"}})
    res = the_app.ta_bort_vecka("2026-07-03")
    assert [w["fredag"] for w in res["veckor"]] == ["2026-07-10"]


def test_indikation_is_valid_json(the_app):
    the_app.spara_vecka({"fredag": "2026-07-03", "priser": {"Diesel B0": "10000"}})
    ctx = the_app.indikation()
    text = json.dumps(app.clean(ctx), allow_nan=False)  # NaN får inte nå webbläsaren
    assert '"app": true' in text and '"hamtad": "2026-12-07 10:00"' in text


@pytest.fixture
def server(the_app):
    srv = app.make_server(port=0, the_app=the_app)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield srv
    srv.shutdown()


def _req(srv, path, host=None):
    port = srv.server_port
    r = urllib.request.Request(f"http://127.0.0.1:{port}{path}", headers={"Host": host or f"127.0.0.1:{port}"})
    try:
        with urllib.request.urlopen(r, timeout=30) as resp:
            return resp.status, resp.read().decode("utf-8")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8")


def test_http_host_check(server):
    assert _req(server, "/api/priser", host="evil.example")[0] == 403
    status, body = _req(server, "/api/priser")
    assert status == 200 and "veckor" in json.loads(body)


def test_http_root_serves_app(server):
    status, body = _req(server, "/")
    assert status == 200 and "let D = null" in body


def test_hidden_attribute_wins_over_flex():
    """Den fristående rapporten döljer flikar/knappar med hidden – CSS display:flex får inte visa dem."""
    assert "[hidden] { display: none !important; }" in prognos.TEMPLATE.read_text(encoding="utf-8")


def test_second_server_on_same_port_fails(the_app):
    """På Windows får två servrar annars samma port (SO_REUSEADDR) – andra starten ska bara öppna webbläsaren."""
    first = app.make_server(port=0, the_app=the_app)
    try:
        with pytest.raises(OSError):
            app.make_server(port=first.server_port, the_app=the_app)
    finally:
        first.server_close()
