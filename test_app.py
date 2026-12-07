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


# ---------- rättningar efter slutgranskning ----------

def _post(srv, path, body=b"{}", headers=None):
    port = srv.server_port
    h = {"Host": f"127.0.0.1:{port}", **(headers or {})}
    r = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=body, headers=h, method="POST")
    try:
        with urllib.request.urlopen(r, timeout=30) as resp:
            return resp.status
    except urllib.error.HTTPError as e:
        return e.code


def test_post_without_app_header_is_rejected(server, tmp_path):
    """En annan webbsida kan skicka text/plain-POST utan förfrågan i förväg; bara appens egen sida sätter
    X-Veckopris-huvudet (som tvingar fram en förfrågan webbläsaren nekar för andra sidor)."""
    body = json.dumps({"fredag": "2026-12-04", "priser": {"Diesel B0": "10000"}}).encode()
    assert _post(server, "/api/priser", body, {"Content-Type": "text/plain"}) == 403
    assert not (tmp_path / "data" / "fredagspriser.csv").exists()
    assert _post(server, "/api/priser", body, {"Content-Type": "application/json", "X-Veckopris": "1"}) == 200


def test_save_succeeds_even_if_preem_cache_is_broken(the_app, monkeypatch):
    def broken(force=False, today=None):
        raise ValueError("Filen kunde inte läsas")
    monkeypatch.setattr(prognos, "fetch_preem_cached", broken)
    res = the_app.spara_vecka({"fredag": "2026-12-04", "priser": {"Diesel B0": "10000"}})
    assert res["veckor"][0]["priser"]["Diesel B0"] == 10000


def test_indication_refreshes_on_new_day(the_app, monkeypatch):
    calls = []
    monkeypatch.setattr(prognos, "fetch_preem_cached",
                        lambda force=False, today=None: calls.append(today) or (_raw(), {}, f"{today} 08:00", None))
    the_app.indikation()
    the_app.indikation()
    the_app.today = pd.Timestamp("2026-12-08")
    ctx = the_app.indikation()
    assert len(calls) == 2 and ctx["generated"] == "2026-12-08"


def test_save_when_file_locked_by_excel(the_app, monkeypatch):
    def locked(src, dst):
        raise PermissionError(13, "Åtkomst nekad")
    monkeypatch.setattr(prognos.os, "replace", locked)
    with pytest.raises(ValueError, match="Excel"):
        the_app.spara_vecka({"fredag": "2026-12-04", "priser": {"Diesel B0": "10000"}})
    assert not list((prognos.DATA).glob("*.tmp"))


def test_indication_rereads_price_file_replaced_outside_app(the_app):
    """Filen kan bytas ut för hand (t.ex. från mail) medan appen körs – indikationen ska då läsa om den."""
    assert the_app.indikation()["has_company"] is False
    prognos.save_company_prices(pd.DataFrame({"Diesel B0": [10000.0]},
                                             index=pd.DatetimeIndex(["2026-11-30"])))
    assert the_app.indikation()["has_company"] is True
    assert the_app.priser()["fil"].endswith("fredagspriser.csv")
