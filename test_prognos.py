import urllib.error
from pathlib import Path

import pytest
import json
from datetime import date

import numpy as np
import pandas as pd

import prognos


# ---------- Task 1: data ----------

def _sheet(header, rows):
    return pd.DataFrame([["Titel", *[None] * (len(header) - 1)], ["Info", *[None] * (len(header) - 1)],
                         header, *rows])


def test_parse_preem_series():
    sheets = {
        "2026": _sheet(["Datum", "95 oktan", "98 oktan", "Diesel", "HVO100 "],
                       [[pd.Timestamp("2026-01-02"), 15.0, 16.0, 16.39, 24.39],
                        [pd.Timestamp("2026-01-03"), np.nan, np.nan, np.nan, np.nan],
                        ["Snitt- dec", 1, 1, 1, 1]]),
        "2019": _sheet(["Datum", "95 oktan", "Diesel"],  # äldre blad utan HVO/98
                       [[pd.Timestamp("2019-12-31"), 14.8, 16.24]]),
    }
    df = prognos.parse_preem(sheets)
    assert list(df.columns) == prognos.SERIES
    assert df.index.is_monotonic_increasing
    assert list(df["Diesel"]) == [16.24, 16.39]
    assert np.isnan(df.loc["2019-12-31", "HVO100"])
    assert df.loc["2026-01-02", "HVO100"] == 24.39


ROW = ('<span>{name}</span></td><td><span class="x">Pris</span><span>{price}</span></td>'
       '<td><span class="x">Gäller fr.om</span><span>{d}</span></td>')


def test_parse_page():
    html = (ROW.format(name="Preem Evolution Diesel", price="20,64 kr/l", d="2026-11-27")
            + ROW.format(name="Preem Evolution Bensin 95", price="15,19 kr/l", d="2026-11-27")
            + ROW.format(name="Preem Evolution Diesel", price="21,32 kr/l", d="2026-11-23")  # truckkort, ignoreras
            + ROW.format(name="ACP Diesel utan RME", price="16 170 kr/m3", d="2026-11-23")
            + ROW.format(name="Bensin 95", price="11 793  kr/m3", d="2026-11-23"))
    daily, bulk = prognos.parse_page(html)
    assert daily["Diesel"] == (pd.Timestamp("2026-11-27"), 20.64)
    assert daily["95 oktan"] == (pd.Timestamp("2026-11-27"), 15.19)
    assert bulk["ACP Diesel utan RME"] == (pd.Timestamp("2026-11-23"), 16170.0)
    assert bulk["Bensin 95"] == (pd.Timestamp("2026-11-23"), 11793.0)
    assert prognos.parse_page("<html>ny layout</html>") == ({}, {})


def test_remove_tax_jump():
    idx = pd.date_range("2026-06-28", periods=5)
    df = pd.DataFrame({s: [20, 20, 20, 17, 17] for s in prognos.SERIES}, index=idx, dtype=float)
    out = prognos.remove_tax_jumps(df)
    assert (out == 20).all().all()


def test_load_company_prices_missing(tmp_path):
    assert prognos.load_company_prices(tmp_path / "saknas.csv").empty


def test_load_company_prices(tmp_path):
    p = tmp_path / "f.csv"
    p.write_text("vecka_fran,Diesel B0,HVO100\n2026-07-06,8300,\n2026-07-13,8350,21000\n", encoding="utf-8")
    df = prognos.load_company_prices(p)
    assert list(df.index) == [pd.Timestamp("2026-07-06"), pd.Timestamp("2026-07-13")]
    assert df.loc["2026-07-13", "Diesel B0"] == 8350
    assert np.isnan(df.loc["2026-07-06", "HVO100"])


def test_append_bulk_dedupes(tmp_path):
    p = tmp_path / "bulk.csv"
    bulk = {"ACP Diesel utan RME": (pd.Timestamp("2026-11-23"), 16170.0)}
    prognos.append_bulk(bulk, p)
    prognos.append_bulk(bulk, p)
    assert len(pd.read_csv(p)) == 1


def test_render_report_injects_data():
    ctx = {"x": 1, "s": "</script><script>"}
    html = prognos.render_report(ctx)
    assert "__DATA__" not in html and "</script><script>" not in html
    blob = html.split("let D = ", 1)[1].split(";\n", 1)[0]
    assert json.loads(blob.replace("<\\/", "</")) == ctx


# ---------- Task 2: nowcast, kalibrering, spann ----------

def _walk(years=10, seed=0):
    rng = np.random.default_rng(seed)
    idx = pd.date_range("2012-01-01", periods=365 * years, freq="D")
    return pd.Series(18 + np.cumsum(rng.normal(0, 0.08, len(idx))), idx)


def test_next_friday():
    assert prognos.next_friday(date(2026, 11, 28)) == pd.Timestamp("2026-12-04")
    assert prognos.next_friday(date(2026, 12, 4)) == pd.Timestamp("2026-12-11")
    assert prognos.next_friday(date(2026, 12, 1)) == pd.Timestamp("2026-12-04")


def test_period_list_days_k1():
    days = prognos.period_list_days(pd.Timestamp("2026-12-04"), k=1)
    assert days == list(pd.to_datetime(["2026-11-30", "2026-12-01", "2026-12-02", "2026-12-03", "2026-12-04"]))


def test_period_mean_fills_unknown():
    F = pd.Timestamp("2026-12-04")
    const = pd.Series(20.0, pd.date_range("2026-11-01", "2026-12-10"))
    assert prognos.period_mean(const, F, asof=F) == (16000.0, 5)
    s = const.copy()
    s[s.index >= "2026-12-01"] = 21.0
    mean, known = prognos.period_mean(s, F, asof=pd.Timestamp("2026-12-01"))
    assert known == 2
    assert abs(mean - (16000 + 16800 * 4) / 5) < 1e-9


def _company_from(series, k, beta, weeks):
    fridays = [pd.Timestamp("2021-01-08") + pd.Timedelta(weeks=i) for i in range(weeks)]
    rows, price = {}, 8000.0
    for F in fridays:
        cur, _ = prognos.period_mean(series, F, asof=F + pd.Timedelta(days=7), k=k)
        prev, _ = prognos.period_mean(series, F - pd.Timedelta(days=7), asof=F + pd.Timedelta(days=7), k=k)
        price += beta * (cur - prev)
        rows[F + pd.Timedelta(days=3)] = price
    return pd.DataFrame({"Diesel B0": rows})


def test_calibrate_recovers_beta_and_k():
    s = _walk()
    daily = pd.DataFrame({"Diesel": s})
    cal = prognos.calibrate(daily, _company_from(s, k=2, beta=2.0, weeks=20), "Diesel B0")
    assert cal["k"] == 2 and abs(cal["beta"] - 2.0) < 0.01 and cal["n"] == 19
    few = prognos.calibrate(daily, _company_from(s, k=2, beta=2.0, weeks=5), "Diesel B0")
    assert (few["beta"], few["k"], few["resid_lo"], few["resid_hi"]) == (1.0, 1, 0.0, 0.0)
    assert prognos.calibrate(daily, pd.DataFrame(), "Diesel B0")["n"] == 0


def test_band_narrows():
    band = prognos.simulate_band(_walk(), k=1, beta=1.0)
    width = {n: hi - lo for n, (lo, hi) in band.items()}
    assert width[5] < 1e-9 < width[0]
    assert width[0] > width[3]


def test_combine():
    assert prognos.combine(-30, 40, -40, 30) == (-50.0, 50.0)


# ---------- Task 3: träffsäkerhet ----------

def test_backtest_company_shapes():
    s = _walk()
    daily = pd.DataFrame({"Diesel": s})
    company = _company_from(s, k=1, beta=1.0, weeks=20)
    cal = prognos.calibrate(daily, company, "Diesel B0")
    bt = prognos.backtest_company(daily, company, "Diesel B0", cal)
    assert list(bt.columns) == ["actual", "tis", "tor"] and len(bt) == 19
    err = bt[["tis", "tor"]].sub(bt["actual"], axis=0).abs().mean()
    assert err["tor"] <= err["tis"]
    assert prognos.backtest_company(daily, pd.DataFrame(), "Diesel B0", cal).empty


def test_band_uses_last_year_by_default():
    rng = np.random.default_rng(1)
    idx = pd.date_range("2015-01-01", periods=365 * 8, freq="D")
    steps = np.r_[rng.normal(0, 0.01, 365 * 7), rng.normal(0, 0.3, 365)]  # lugnt länge, oroligt sista året
    s = pd.Series(18 + np.cumsum(steps), idx)
    lo, hi = prognos.simulate_band(s, k=1)[0]
    lo_all, hi_all = prognos.simulate_band(s, k=1, since="2009-01-01")[0]
    assert hi - lo > 2 * (hi_all - lo_all)


# ---------- Rättningar efter slutgranskning ----------

def test_remove_tax_jump_detects_month_start_tax_change():
    idx = pd.date_range("2026-09-28", periods=7)
    df = pd.DataFrame({"Diesel": [20, 20, 20, 21.05, 21.05, 21.05, 21.15],
                       "HVO100": [30, 30, 30, 30.65, 30.65, 30.65, 30.65],
                       "95 oktan": [15, 15, 15, 16.6, 16.6, 16.6, 16.7],
                       "98 oktan": [16, 16, 16, 17.6, 17.6, 17.6, 17.7]}, index=idx)
    out = prognos.remove_tax_jumps(df)
    assert abs(out.loc["2026-10-02", "Diesel"] - 20) < 1e-9 and abs(out.loc["2026-10-02", "95 oktan"] - 15) < 1e-9
    assert abs(out.loc["2026-10-04", "95 oktan"] - 15.1) < 1e-9  # vanlig marknadsrörelse senare ligger kvar


def test_period_mean_does_not_count_gap_days_as_known():
    F = pd.Timestamp("2026-12-04")  # listdagar 30 nov – 4 dec
    s = pd.Series({pd.Timestamp("2026-11-30"): 20.0, pd.Timestamp("2026-12-03"): 21.0})  # 1–2 dec saknas
    _, known = prognos.period_mean(s, F, asof=pd.Timestamp("2026-12-03"))
    assert known == 2


def test_load_company_prices_swedish_excel(tmp_path):
    p = tmp_path / "f.csv"
    p.write_text("vecka_fran;Diesel B0;HVO100\n2026-07-06;8 300;\n2026-07-13;8350,5;21000\n2026-07-13;8360;21000\n",
                 encoding="utf-8-sig")
    df = prognos.load_company_prices(p)
    assert list(df.index) == [pd.Timestamp("2026-07-06"), pd.Timestamp("2026-07-13")]
    assert df.loc["2026-07-06", "Diesel B0"] == 8300 and df.loc["2026-07-13", "Diesel B0"] == 8360
    empty = tmp_path / "tom.csv"
    empty.write_text("", encoding="utf-8")
    assert prognos.load_company_prices(empty).empty


def test_report_says_coverage_is_in_sample():
    assert "samma veckor" in prognos.TEMPLATE.read_text(encoding="utf-8").split("Inom spannet", 1)[1][:200]


def test_load_company_prices_text_blocks(tmp_path):
    p = tmp_path / "f.csv"
    p.write_text("Alla priser är exklusive moms\r\n\r\n03/07\r\n\r\nDiesel B0: 10000,00\r\nE10: 11000,00\r\n"
                 "Bensin 95: 9000,00\r\n\r\n10/07\r\n\r\nDiesel B0: 10500,50 \r\nE32: 12000,25\r\n", encoding="utf-8")
    df = prognos.load_company_prices(p, today=date(2026, 11, 29))
    assert list(df.index) == [pd.Timestamp("2026-07-06"), pd.Timestamp("2026-07-13")]  # fredagsbesked + 3 dagar
    assert df.loc["2026-07-13", "Diesel B0"] == 10500.5
    assert df.loc["2026-07-06", "Eldningsolja E10"] == 11000.0
    assert df.loc["2026-07-13", "Eldningsolja E32"] == 12000.25
    assert np.isnan(df.loc["2026-07-13", "Bensin 95"])
    # datum utan år som ligger efter idag hör till förra året
    p.write_text("19/12\nDiesel B0: 9000\n", encoding="utf-8")
    assert prognos.load_company_prices(p, today=date(2026, 11, 29)).index[0] == pd.Timestamp("2025-12-22")


# ---------- Lokal app, Task 1: delbara delar ----------

def _raw(years=2):
    idx = pd.date_range("2025-01-01", periods=365 * years, freq="D")
    rng = np.random.default_rng(5)
    return pd.DataFrame({s: 15 + np.cumsum(rng.normal(0, 0.05, len(idx))) for s in prognos.SERIES}, index=idx)


def test_build_context_keys():
    ctx = prognos.build_context(_raw(), pd.DataFrame(), pd.Timestamp("2026-12-07"))
    assert {"generated", "friday", "known", "has_company", "products", "accuracy", "coverage",
            "history", "periods"} <= set(ctx)
    assert [p["name"] for p in ctx["products"]] == list(prognos.PRODUCTS)


def test_save_company_prices_roundtrip(tmp_path):
    df = pd.DataFrame({"Diesel B0": [10000.5, np.nan]},
                      index=pd.to_datetime(["2026-07-06", "2026-07-13"]).rename("vecka_fran"))
    p = tmp_path / "f.csv"
    prognos.save_company_prices(df, p)
    back = prognos.load_company_prices(p)
    assert back.loc["2026-07-06", "Diesel B0"] == 10000.5 and np.isnan(back.loc["2026-07-13", "Diesel B0"])


def test_migrate_text_file(tmp_path):
    p = tmp_path / "fredagspriser.csv"
    p.write_text("03/07\nDiesel B0: 10000,00\n\n10/07\nDiesel B0: 10100,00\n", encoding="utf-8")
    assert prognos.migrate_company_file(p, today=date(2026, 12, 7)) is True
    assert (tmp_path / "fredagspriser_original.txt").exists()
    df = prognos.load_company_prices(p)
    assert list(df.index) == list(pd.to_datetime(["2026-07-06", "2026-07-13"]))
    assert prognos.migrate_company_file(p) is False


def test_migrate_moves_friday_rows(tmp_path):
    p = tmp_path / "fredagspriser.csv"
    p.write_text("vecka_fran,Diesel B0\n2026-07-03,10000\n2026-07-13,10100\n", encoding="utf-8")
    assert prognos.migrate_company_file(p) is True
    assert list(prognos.load_company_prices(p).index) == list(pd.to_datetime(["2026-07-06", "2026-07-13"]))


def _fake_preem(monkeypatch, tmp_path, fail=False):
    """Pekar om cachen och ersätter nedladdning/xls-läsning med syntetisk data."""
    calls = []
    monkeypatch.setattr(prognos, "PREEM_CACHE", tmp_path / "cache")
    monkeypatch.setattr(prognos, "BULK_FILE", tmp_path / "bulk.csv")

    def fake_download():
        calls.append(1)
        if fail:
            raise urllib.error.URLError("offline")
        return b"XLS", "<html></html>"

    def fake_read(data):
        if data != b"XLS":
            raise ValueError("inte en prishistorik")
        return _raw()
    monkeypatch.setattr(prognos, "_download_preem", fake_download)
    monkeypatch.setattr(prognos, "read_preem_xls", fake_read)
    return calls


def test_fetch_cached_uses_fresh_cache(tmp_path, monkeypatch):
    calls = _fake_preem(monkeypatch, tmp_path)
    raw, _, hamtad, varning = prognos.fetch_preem_cached(today=date(2026, 12, 7))
    n = len(calls)
    prognos.fetch_preem_cached(today=date(2026, 12, 7))
    assert len(calls) == n and varning is None and not raw.empty and hamtad.startswith("2026-12-07")


def test_fetch_cached_falls_back_on_error(tmp_path, monkeypatch):
    _fake_preem(monkeypatch, tmp_path)
    prognos.fetch_preem_cached(today=date(2026, 12, 6))
    _fake_preem(monkeypatch, tmp_path, fail=True)
    raw, _, _, varning = prognos.fetch_preem_cached(today=date(2026, 12, 7))
    assert not raw.empty and "Kunde inte hämta" in varning


def test_fetch_cached_without_cache_raises(tmp_path, monkeypatch):
    _fake_preem(monkeypatch, tmp_path, fail=True)
    with pytest.raises(RuntimeError):
        prognos.fetch_preem_cached(today=date(2026, 12, 7))


def test_store_preem_upload_rejects_garbage(tmp_path, monkeypatch):
    monkeypatch.setattr(prognos, "PREEM_CACHE", tmp_path / "cache")
    with pytest.raises(ValueError):
        prognos.store_preem_upload(b"inte excel")


def test_current_price_estimate_uses_model_not_bulk():
    """Saknas veckans pris uppskattas det med modellens skatterensade förändring – inte bulkpriset
    (som innehåller skatt och gav +1 747 kr/m³ vid skattehöjningen 2026-12-01)."""
    idx = pd.date_range("2026-11-01", "2026-12-10")
    s = pd.Series(20.0, idx)
    s[s.index >= "2026-12-01"] = 21.25  # +1,25 kr/l inkl moms = +1 000 kr/m³ utan moms
    company = pd.DataFrame({"Diesel B0": {pd.Timestamp("2026-11-30"): 10000.0}})
    cur, est = prognos.current_price(company, "Diesel B0", pd.Timestamp("2026-12-07"), s)
    assert est is True
    assert abs(cur - (10000 + 1000 * 4 / 5)) < 1e-6  # 4 av 5 listdagar i perioden efter höjningen
    cur, est = prognos.current_price(company, "Diesel B0", pd.Timestamp("2026-11-30"), s)
    assert (cur, est) == (10000.0, False)


def test_fetch_cached_falls_back_on_http_protocol_error(tmp_path, monkeypatch):
    """Proxy/portal på jobbet kan ge http.client-fel som inte är OSError."""
    import http.client
    _fake_preem(monkeypatch, tmp_path)
    prognos.fetch_preem_cached(today=date(2026, 12, 6))
    monkeypatch.setattr(prognos, "_download_preem", lambda: (_ for _ in ()).throw(http.client.IncompleteRead(b"")))
    _, _, _, varning = prognos.fetch_preem_cached(today=date(2026, 12, 7))
    assert "Kunde inte hämta" in varning


def test_downloads_use_windows_certificate_store(monkeypatch):
    """Jobbnätverk med egna certifikat (SSL-inspektion) godkänns av Windows men inte av Pythons egen lista –
    nedladdningen ska därför verifiera mot operativsystemets certifikat (truststore), aldrig stänga av kontrollen."""
    import ssl
    import truststore
    seen = {}

    class Resp:
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def read(self): return b"ok"

    def fake_urlopen(req, timeout=None, context=None):
        seen["context"] = context
        return Resp()
    monkeypatch.setattr(prognos.urllib.request, "urlopen", fake_urlopen)
    assert prognos._get("https://example.com") == b"ok"
    ctx = seen["context"]
    assert isinstance(ctx, truststore.SSLContext) and ctx.verify_mode == ssl.CERT_REQUIRED


def test_load_company_prices_excel_ansi(tmp_path):
    """Svenskt Excel sparar 'CSV (semikolonavgränsad)' i Windows-1252, inte UTF-8 – 'ä' får inte krascha."""
    p = tmp_path / "f.csv"
    p.write_bytes("vecka_fran;Diesel B0;Diesel B0 färgad\n2026-07-06;10000;9900\n".encode("cp1252"))
    df = prognos.load_company_prices(p)
    assert df.loc["2026-07-06", "Diesel B0 färgad"] == 9900
