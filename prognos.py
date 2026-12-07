"""Daglig indikation av Preems nästa veckopris (fredagsbesked) per produkt.

Preems veckopris bygger på snittet av Rotterdamnoteringar fre–tors veckan före. Noteringarna är inte
öppna, men Preems dagliga listpris följer samma marknad med ungefär en dags fördröjning. Snittet av
listpriset över noteringsdagarna ger därför en indikation på nästa fredagsbesked.

Kör: python prognos.py [--preem lokal_fil.xls]   → output/rapport.html
"""
import argparse
import http.client
import io
import json
import re
import ssl
import sys
import time
import urllib.error
import urllib.request
import os
import warnings
from datetime import date, datetime
from pathlib import Path

import numpy as np
import pandas as pd
import truststore

PREEM_PAGE = "https://www.preem.se/foretag/listpriser/"
PREEM_XLS_RE = r"https://www\.datocms-assets\.com/[^\"']*prishistorik-listpriser[^\"']*\.xls"
HERE = Path(__file__).resolve().parent
TEMPLATE = HERE / "rapport_mall.html"
OUTPUT = HERE / "output"
DATA = HERE / "data"
COMPANY_FILE = DATA / "fredagspriser.csv"
BULK_FILE = DATA / "preem_bulk.csv"
PREEM_CACHE = DATA / "preem_cache"

SERIES = ["Diesel", "HVO100", "95 oktan", "98 oktan"]
PRODUCTS = {  # produkt → daglig serie som följer samma notering
    "Diesel B0": "Diesel",
    "Diesel B7": "Diesel",  # ponytail: RME-andelen (7 %) ignoreras; egen serie om B7 avviker i träffsäkerheten
    "Diesel B0 färgad": "Diesel",
    "Eldningsolja E10": "Diesel",
    "Eldningsolja E32": "Diesel",
    "HVO100": "HVO100",
    "Bensin 95": "95 oktan",
    "Bensin 98": "98 oktan",
}
BULK_FOR = {  # produkt → rad i Preems bulkprislista (kr/m³) på webben
    "Diesel B0": "ACP Diesel utan RME",
    "Diesel B7": "ACP Diesel utan RME",
    "Diesel B0 färgad": "Diesel MK1 färgad",
    "Eldningsolja E10": "Eldningsolja E10",
    "Eldningsolja E32": "Eldningsolja E32",
    "HVO100": "HVO100",
    "Bensin 95": "Bensin 95",
    "Bensin 98": "Bensin 98",
}
DAILY_ON_PAGE = {"Preem Evolution Diesel": "Diesel", "Preem Evolution Bensin 95": "95 oktan", "Bensin 98": "98 oktan"}
VAT = 1.25


def _ssl_context():
    """Verifiera mot operativsystemets certifikat (Windows certifikatarkiv), inte Pythons egen lista.
    Jobbnätverk med SSL-inspektion använder ett företagscertifikat som bara finns i Windows."""
    return truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)


def _get(url, tries=4):
    req = urllib.request.Request(url, headers={"User-Agent": "dieselprognos/1.0"})
    for attempt in range(tries):
        try:
            with urllib.request.urlopen(req, timeout=60, context=_ssl_context()) as r:
                return r.read()
        except urllib.error.HTTPError as e:
            if e.code != 429 or attempt == tries - 1:
                raise
            time.sleep(20 * (attempt + 1))


def parse_preem(sheets):
    """Ett blad per år; rubrikrad börjar med 'Datum'. Returnerar dagliga priser (kr/l) för SERIES."""
    parts = []
    for df in sheets.values():
        hdr = df.index[df[0].astype(str).str.startswith("Datum")][0]
        cols = [str(c).strip() for c in df.loc[hdr]]
        body = df.loc[hdr + 1:].copy()
        body.columns = cols
        body.index = pd.to_datetime(body["Datum"], errors="coerce")  # 'Snitt-'-rader → NaT
        body = body[body.index.notna()].reindex(columns=SERIES).apply(pd.to_numeric, errors="coerce")
        parts.append(body.dropna(how="all"))  # framtida tomma rader bort
    df = pd.concat(parts).sort_index()
    return df[~df.index.duplicated(keep="last")].astype(float).rename_axis(None)


def _num(s):
    return float(re.sub(r"\s", "", s).replace(",", "."))


def parse_page(html):
    """Preems listprissida → (dagliga företagskortspriser kr/l, bulkpriser kr/m³), båda {namn: (datum, pris)}.
    Första förekomsten av varje namn vinner (företagskortstabellen kommer först)."""
    daily, bulk = {}, {}
    rows = re.findall(r"<span>([^<]{2,60})</span></td><td[^>]*><span[^>]*>[^<]*</span><span>([^<]+)</span></td>"
                      r"<td[^>]*><span[^>]*>[^<]*</span><span>(\d{4}-\d\d-\d\d)</span>", html)
    bulk_names = set(BULK_FOR.values())
    for name, price, d in rows:
        name = name.strip()
        if price.endswith("kr/l") and name in DAILY_ON_PAGE:
            daily.setdefault(DAILY_ON_PAGE[name], (pd.Timestamp(d), _num(price[:-4])))
        elif price.endswith("kr/m3") and name in bulk_names:
            bulk.setdefault(name, (pd.Timestamp(d), _num(price[:-5])))
    return daily, bulk


def read_preem_xls(data):
    """Preems prishistorik (xls-bytes) → dagliga priser. ValueError om filen inte går att läsa."""
    try:
        return parse_preem(pd.read_excel(io.BytesIO(data), sheet_name=None, header=None))
    except Exception as e:  # xlrd/pandas kastar många olika fel för fel filtyp
        raise ValueError(f"Filen kunde inte läsas som Preems prishistorik ({e}).") from e


def _download_preem():
    """Hämtar listprissidan och prishistoriken → (xls-bytes, html)."""
    html = _get(PREEM_PAGE).decode("utf-8", "replace")
    m = re.search(PREEM_XLS_RE, html)
    if not m:
        raise RuntimeError(f"Hittade ingen prishistorik-länk på {PREEM_PAGE}.")
    return _get(m.group(0)), html


def apply_page(df, html):
    """Lägger till dagens priser från listprissidan; returnerar (dagliga priser, bulkpriser)."""
    daily_now, bulk = parse_page(html or "")
    if html and not daily_now:
        print("Varning: kunde inte läsa dagens priser från Preems sida – använder bara prishistoriken.")
    df = df.copy()
    for series, (d, price) in daily_now.items():
        if d not in df.index or np.isnan(df.loc[d, series]):
            df.loc[d, series] = price
    return df.sort_index(), bulk


def fetch_preem(path=None):
    """Dagliga priser och bulkpriser – från lokal xls (path) eller direkt från Preem."""
    if path is not None:
        return read_preem_xls(Path(path).read_bytes()), {}
    xls, html = _download_preem()
    return apply_page(read_preem_xls(xls), html)


def _cache_files():
    return PREEM_CACHE / "preem.xls", PREEM_CACHE / "listpriser.html", PREEM_CACHE / "hamtad.txt"


def _load_cache():
    xls, html, stamp = _cache_files()
    if not xls.exists():
        return None
    raw, bulk = apply_page(read_preem_xls(xls.read_bytes()), html.read_text(encoding="utf-8") if html.exists() else "")
    return raw, bulk, stamp.read_text(encoding="utf-8").strip() if stamp.exists() else "okänt datum"


def fetch_preem_cached(force=False, today=None):
    """Preem-data med dagscache i data/preem_cache → (dagliga priser, bulk, hämtad, varning eller None).
    Misslyckas hämtningen används senaste cache med varning; finns ingen cache → RuntimeError."""
    today = today or date.today()
    xls_f, html_f, stamp_f = _cache_files()
    cached = _load_cache()
    if cached and not force and cached[2].startswith(f"{today:%Y-%m-%d}"):
        return (*cached, None)
    try:
        xls, html = _download_preem()
        raw, bulk = apply_page(read_preem_xls(xls), html)
    except (OSError, RuntimeError, ValueError, http.client.HTTPException) as e:  # URLError/HTTPError är OSError
        if cached:
            return (*cached, f"Kunde inte hämta från Preem – visar data hämtad {cached[2]}. ({e})")
        raise RuntimeError(f"Kunde inte hämta från Preem och ingen sparad data finns ({e}).") from e
    PREEM_CACHE.mkdir(parents=True, exist_ok=True)
    xls_f.write_bytes(xls)
    html_f.write_text(html, encoding="utf-8")
    stamp = f"{today:%Y-%m-%d} {datetime.now():%H:%M}"
    stamp_f.write_text(stamp, encoding="utf-8")
    try:
        append_bulk(bulk)
    except OSError as e:
        print(f"Varning: kunde inte spara bulkpriser ({e}).")
    return raw, bulk, stamp, None


def store_preem_upload(data):
    """Manuellt nedladdad prishistorik ersätter cachen (om Preems sida slutat fungera)."""
    read_preem_xls(data)  # ValueError om det inte är en prishistorik
    xls_f, _, stamp_f = _cache_files()
    PREEM_CACHE.mkdir(parents=True, exist_ok=True)
    xls_f.write_bytes(data)
    stamp_f.write_text(f"{datetime.now():%Y-%m-%d %H:%M} (uppladdad fil)", encoding="utf-8")


def tax_dates(daily):
    """Skatteändringar: varje 1 jan och 1 jul, plus månadens första dag när 95 och 98 hoppar exakt lika mycket
    (minst 0,30 kr/l) – så ser skatteändringar ut i Preems listpris (t.ex. 2026-05-01 och 2026-10-01)."""
    years = range(daily.index.min().year, daily.index.max().year + 1)
    dates = {pd.Timestamp(y, m, 1) for y in years for m in (1, 7)}
    x = daily[["95 oktan", "98 oktan"]].ffill().diff()
    same = (x["95 oktan"] - x["98 oktan"]).abs() < 0.005
    dates |= set(x.index[(x.index.day == 1) & same & (x["95 oktan"].abs() >= 0.3)])
    return sorted(dates)


def remove_tax_jumps(daily, dates=None):
    """Tar bort prishoppet på skattedatum så att perioder kan jämföras.
    Avtalspriset är exklusive skatt; listpriset inkluderar skatt."""
    # ponytail: dagens marknadsrörelse på skattedatumet rensas också bort (±~0,1 kr/l); explicit skattetabell om det syns
    out = daily.copy()
    if dates is None:
        dates = tax_dates(daily)
    for d in dates:
        prev = out.loc[:d - pd.Timedelta(days=1)].ffill().iloc[-1:] if (out.index < d).any() else None
        if prev is None or d not in out.index:
            continue
        jump = (out.loc[d] - prev.iloc[0]).fillna(0)
        out.loc[out.index >= d] -= jump
    return out


ALIASES = {"E10": "Eldningsolja E10", "E32": "Eldningsolja E32"}


def _parse_text_blocks(text, today):
    """Fritt textformat: en rad 'dd/mm' (fredagsbeskedet) följd av rader 'Produkt: 10000,00'.
    Datum utan år antas vara senast passerade sådana datum. Index = måndagen efter beskedet."""
    rows, friday = {}, None
    for line in text.splitlines():
        line = line.strip()
        if m := re.fullmatch(r"(\d{1,2})/(\d{1,2})(?:/(\d{2,4}))?", line):
            day, month, year = int(m[1]), int(m[2]), m[3]
            if year:
                friday = pd.Timestamp(int(year) + (2000 if len(year) == 2 else 0), month, day)
            else:
                friday = pd.Timestamp(today.year, month, day)
                if friday > pd.Timestamp(today):
                    friday = friday.replace(year=today.year - 1)
        elif friday is not None and (m := re.fullmatch(r"(.+?):\s*([\d\s.,]+)", line)):
            name = ALIASES.get(m[1].strip(), m[1].strip())
            if name not in PRODUCTS:
                print(f"Varning: okänd produkt '{name}' i fredagspriser – ignoreras.")
                continue
            rows.setdefault(friday + pd.Timedelta(days=3), {})[name] = _num(m[2])
    df = pd.DataFrame.from_dict(rows, orient="index").sort_index()
    return df.reindex(columns=[c for c in PRODUCTS if c in df.columns]).rename_axis("vecka_fran")


def _read_text(path):
    """Text från fil i UTF-8 eller – om den sparats i svenskt Excel – Windows-1252."""
    if not path.exists():
        return ""
    data = path.read_bytes()
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return data.decode("cp1252")


def load_company_prices(path=None, today=None):
    """Företagets fredagspriser (kr/m³): index = vecka_fran (måndag), en kolumn per produkt.
    Läser antingen CSV enligt fredagspriser_mall.csv eller fritt textformat ('03/07' + 'Diesel B0: 10000,00')."""
    path = Path(path or COMPANY_FILE)
    text = _read_text(path)
    if not text.strip():
        return pd.DataFrame()
    if "vecka_fran" not in text.splitlines()[0]:
        return _parse_text_blocks(text, today or date.today())
    # sep=None gissar avgränsare: svenskt Excel sparar med ';' och decimalkomma
    df = pd.read_csv(io.StringIO(text), sep=None, engine="python", dtype=str)
    df.columns = [c.strip() for c in df.columns]
    df["vecka_fran"] = pd.to_datetime(df["vecka_fran"].str.strip())
    df = df.drop_duplicates("vecka_fran", keep="last").set_index("vecka_fran").sort_index()
    not_monday = df.index[df.index.day_of_week != 0]
    if len(not_monday):
        print(f"Varning: vecka_fran ska vara måndagen veckan priset gäller – kontrollera {', '.join(f'{d:%Y-%m-%d}' for d in not_monday)}")
    clean = df.apply(lambda c: c.str.replace(r"\s", "", regex=True).str.replace(",", "."))
    return clean.apply(pd.to_numeric, errors="coerce")


def save_company_prices(df, path=None):
    """Skriver fredagspriser i tabellformat via temporärfil, så att en krasch aldrig lämnar en halv fil."""
    path = Path(path or COMPANY_FILE)
    path.parent.mkdir(parents=True, exist_ok=True)
    out = df.sort_index().copy()
    out.index = pd.DatetimeIndex(out.index).strftime("%Y-%m-%d")
    tmp = path.with_name(path.name + ".tmp")
    out.rename_axis("vecka_fran").to_csv(tmp, encoding="utf-8")
    try:
        os.replace(tmp, path)
    except PermissionError:  # Windows: filen är öppen i Excel
        tmp.unlink(missing_ok=True)
        raise ValueError(f"Kunde inte spara – stäng {path.name} i Excel (eller annat program) och försök igen.") from None


def migrate_company_file(path=None, today=None):
    """Textformat → tabellformat (original sparas som fredagspriser_original.txt); rader där vecka_fran
    är en fredag (beskedets datum) flyttas till måndagen efter. True om filen ändrades."""
    path = Path(path or COMPANY_FILE)
    text = _read_text(path)
    if not text.strip():
        return False
    df = load_company_prices(path, today=today)
    if "vecka_fran" not in text.splitlines()[0]:
        backup = path.with_name("fredagspriser_original.txt")
        if not backup.exists():
            backup.write_text(text, encoding="utf-8")
        save_company_prices(df, path)
        return True
    fridays = df.index.day_of_week == 4
    if not fridays.any():
        return False
    df.index = df.index.where(~fridays, df.index + pd.Timedelta(days=3))
    save_company_prices(df[~df.index.duplicated(keep="last")], path)
    return True


def append_bulk(bulk, path=None):
    """Sparar Preems bulkpriser så att egen historik byggs upp."""
    if not bulk:
        return
    path = Path(path or BULK_FILE)
    new = pd.DataFrame([(d.date().isoformat(), name, p) for name, (d, p) in bulk.items()],
                       columns=["datum", "rad", "kr_m3"])
    if path.exists():
        new = pd.concat([pd.read_csv(path), new])
    path.parent.mkdir(exist_ok=True)
    new.drop_duplicates(["datum", "rad"], keep="last").sort_values(["datum", "rad"]).to_csv(path, index=False)


def render_report(ctx):
    """Fyller mallen med data som JSON. '</' escapas så att text aldrig kan stänga <script>."""
    blob = json.dumps(ctx, ensure_ascii=False).replace("</", "<\\/")
    return TEMPLATE.read_text(encoding="utf-8").replace("__DATA__", blob, 1)


# ---------- Noteringsperiod och indikation ----------

BAND_Q = 0.075  # 7,5/92,5 %-kvantiler gav ~80 % träff i tidigare kalibrering
MIN_WEEKS = 8   # färre veckopar än så → standardvärden i stället för kalibrering
WEEK = pd.Timedelta(days=7)


def next_friday(today):
    """Nästa fredagsbesked: första fredag efter idag (på fredagen är dagens besked redan känt)."""
    today = pd.Timestamp(today).normalize()
    return today + pd.Timedelta(days=(4 - today.weekday()) % 7 or 7)


def period_list_days(friday, k=1):
    """Noteringar fre, mån–tors före beskedet → listpriset k vardagar senare."""
    quotes = [friday - pd.Timedelta(days=d) for d in (7, 4, 3, 2, 1)]
    return [q + pd.offsets.BDay(k) if k else q for q in quotes]


def period_mean(series, friday, asof, k=1):
    """Snitt av listpris över periodens listdagar i kr/m³ utan moms, och antal kända dagar.
    Dagar efter asof (eller efter seriens sista värde) fylls med senast kända värde."""
    s = series.dropna()
    cutoff = min(pd.Timestamp(asof), s.index.max())
    days = period_list_days(friday, k)
    vals = [s.asof(min(d, cutoff)) for d in days]
    # bara dagar med faktiskt pris räknas som kända (Preems xls kan sakna dagar före sidans dagspris)
    return float(np.mean(vals)) / VAT * 1000, sum(d <= cutoff and d in s.index for d in days)


def nowcast(series, friday, asof, k=1, beta=1.0):
    """Väntad förändring (kr/m³) i fredagsbeskedet `friday` mot förra veckans besked, och antal kända dagar."""
    cur, known = period_mean(series, friday, asof, k)
    prev, _ = period_mean(series, friday - WEEK, asof, k)
    return beta * (cur - prev), known


def _company_pairs(company, product):
    """(fredag, verklig förändring) för på varandra följande veckor där båda priserna finns."""
    if company.empty or product not in company:
        return []
    s = company[product].dropna()
    return [(v - pd.Timedelta(days=3), s[v] - s[v - WEEK]) for v in s.index if v - WEEK in s.index]


def calibrate(daily, company, product):
    """β (genomslag) och k (förskjutning i vardagar) mot företagets fredagspriser, plus restfelets kvantiler."""
    pairs = _company_pairs(company, product)
    default = {"beta": 1.0, "k": 1, "resid_lo": 0.0, "resid_hi": 0.0, "n": len(pairs)}
    if len(pairs) < MIN_WEEKS:
        return default
    series = daily[PRODUCTS[product]]
    y = np.array([a for _, a in pairs])
    best = None
    for k in (0, 1, 2):
        x = np.array([nowcast(series, F, F + WEEK, k)[0] for F, _ in pairs])
        beta = float(x @ y / (x @ x)) if x @ x else 1.0
        resid = y - beta * x
        if best is None or np.abs(resid).mean() < best[0]:
            best = (np.abs(resid).mean(), k, beta, resid)
    _, k, beta, resid = best
    return {"beta": beta, "k": k, "resid_lo": float(np.quantile(resid, BAND_Q)),
            "resid_hi": float(np.quantile(resid, 1 - BAND_Q)), "n": len(pairs)}


def simulate_band(series, k=1, beta=1.0, since=None):
    """Hur mycket ändras indikationen av de dagar som ännu inte är kända? Kvantiler av
    (slutlig − tidig indikation) per antal kända dagar 0–5. Standard: senaste årets veckor, eftersom
    rörligheten varierar kraftigt mellan år (hela historiken gav 60–70 % träff, senaste året ~80 %)."""
    s = series.dropna()
    since = since or s.index.max() - pd.Timedelta(days=365)
    errs = {n: [] for n in range(6)}
    for F in pd.date_range(max(pd.Timestamp(since), s.index.min() + 3 * WEEK), s.index.max() - WEEK, freq="W-FRI"):
        days = period_list_days(F, k)
        full, _ = nowcast(s, F, days[-1], k, beta)
        for n in range(6):
            asof = days[n - 1] if n else days[0] - pd.Timedelta(days=1)
            errs[n].append(full - nowcast(s, F, asof, k, beta)[0])
    return {n: (float(np.quantile(e, BAND_Q)), float(np.quantile(e, 1 - BAND_Q))) for n, e in errs.items()}


def combine(lo, hi, rlo, rhi):
    """Lägger ihop två oberoende felkällor (okända dagar + skillnad listpris/företagspris)."""
    return -float(np.hypot(lo, rlo)), float(np.hypot(hi, rhi))


def backtest_company(daily, company, product, cal):
    """Indikationen på tisdag och torsdag före varje fredagsbesked mot verklig förändring (kr/m³).
    OBS: β och k är kalibrerade på samma veckor, så träffsäkerheten blir något för optimistisk."""
    pairs = _company_pairs(company, product)
    if not pairs:
        return pd.DataFrame(columns=["actual", "tis", "tor"])
    series = daily[PRODUCTS[product]]
    rows = {F: {"actual": a,
                "tis": nowcast(series, F, F - pd.Timedelta(days=3), cal["k"], cal["beta"])[0],
                "tor": nowcast(series, F, F - pd.Timedelta(days=1), cal["k"], cal["beta"])[0]}
            for F, a in pairs}
    return pd.DataFrame.from_dict(rows, orient="index")[["actual", "tis", "tor"]]


DEADBAND = 50  # kr/m³ (= 0,05 kr/l); mindre förändring räknas som oförändrat


def _dir_word(x):
    return "UPP" if x > DEADBAND else "NER" if x < -DEADBAND else "OFÖRÄNDRAT"


def current_price(company, product, week_start, series, k=1, beta=1.0):
    """Företagets pris för veckan som börjar week_start: (pris, uppskattat?). Saknas veckan används senaste
    ifyllda pris + modellens (skatterensade) förändring för varje missat fredagsbesked sedan dess."""
    if company.empty or product not in company:
        return None, False
    s = company[product].dropna()
    s = s[s.index <= week_start]
    if s.empty:
        return None, False
    if s.index[-1] == week_start:
        return float(s.iloc[-1]), False
    missed = pd.date_range(s.index[-1] + pd.Timedelta(days=4), week_start - pd.Timedelta(days=3), freq="W-FRI")
    # ponytail: uppskattningen är lika osäker som indikationen; fyll i veckans pris för exakt nivå
    change = sum(nowcast(series, F, F + WEEK, k, beta)[0] for F in missed)
    return float(s.iloc[-1] + change), True


def build_context(raw, company, today):
    """All data rapporten behöver, för fredagsbeskedet efter `today`."""
    daily = remove_tax_jumps(raw)
    today = pd.Timestamp(today).normalize()
    F = next_friday(today)
    week_start = F - pd.Timedelta(days=4)  # veckan som gäller nu började måndagen efter förra beskedet

    bands, products, accuracy, hits = {}, [], [], []
    for product, series in PRODUCTS.items():
        cal = calibrate(daily, company, product)
        key = (series, cal["k"])
        if key not in bands:
            bands[key] = simulate_band(daily[series], cal["k"])
        delta, known = nowcast(daily[series], F, today, cal["k"], cal["beta"])
        blo, bhi = (cal["beta"] * x for x in bands[key][known])
        lo, hi = combine(min(blo, bhi), max(blo, bhi), cal["resid_lo"], cal["resid_hi"])
        cur, estimated = current_price(company, product, week_start, daily[series], cal["k"], cal["beta"])
        products.append({"name": product, "series": series, "known": known, "current": cur,
                         "current_estimated": estimated, "delta": delta, "lo": delta + lo, "hi": delta + hi,
                         "dir": _dir_word(delta), "beta": cal["beta"], "k": cal["k"], "n": cal["n"]})
        bt = backtest_company(daily, company, product, cal)
        for F_, r in bt.iterrows():
            accuracy.append({"friday": f"{F_:%Y-%m-%d}", "product": product,
                             "actual": r["actual"], "tis": r["tis"], "tor": r["tor"]})
            for col, asof in (("tis", F_ - pd.Timedelta(days=3)), ("tor", F_ - pd.Timedelta(days=1))):
                n = nowcast(daily[series], F_, asof, cal["k"])[1]
                b_lo, b_hi = (cal["beta"] * x for x in bands[key][n])
                l, h = combine(min(b_lo, b_hi), max(b_lo, b_hi), cal["resid_lo"], cal["resid_hi"])
                hits.append(r[col] + l <= r["actual"] <= r[col] + h)

    hist = raw["Diesel"].dropna()
    hist = hist[hist.index >= today - pd.Timedelta(days=120)]
    periods = []
    for f in pd.date_range(hist.index.min() + WEEK, F, freq="W-FRI"):
        days = period_list_days(f, 1)
        m, _ = period_mean(raw["Diesel"], f, today, 1)
        periods.append({"friday": f"{f:%Y-%m-%d}", "start": f"{days[0]:%Y-%m-%d}", "end": f"{days[-1]:%Y-%m-%d}",
                        "mean": round(m / 1000 * VAT, 3), "partial": bool(days[-1] > hist.index.max())})
    return {
        "generated": f"{today:%Y-%m-%d}",
        "friday": f"{F:%Y-%m-%d}",
        "known": products[0]["known"],
        "has_company": not company.empty,
        "products": products,
        "accuracy": accuracy,
        "coverage": float(np.mean(hits)) if hits else None,
        "history": [[f"{d:%Y-%m-%d}", round(float(v), 2)] for d, v in hist.items()],
        "periods": periods,
    }


def print_summary(ctx):
    print(f"Indikation {ctx['generated']} för fredagsbeskedet {ctx['friday']} (kr/m³, utan moms och skatt)")
    for p in ctx["products"]:
        now = f"{p['current']:>8.0f}{'*' if p['current_estimated'] else ' '}" if p["current"] is not None else "       – "
        print(f"  {p['name']:<18} nu {now}  väntad {p['delta']:+6.0f}  spann {p['lo']:+6.0f} till {p['hi']:+6.0f}"
              f"  {p['dir']:<10} ({p['known']} av 5 dagar kända)")
    if not ctx["has_company"]:
        print(f"  (Inga fredagspriser i {COMPANY_FILE} – visar bara förändringar, okalibrerat.)")


def write_report(ctx, path=None):
    path = Path(path or OUTPUT / "rapport.html")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(render_report(ctx), encoding="utf-8")
    return path


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--preem", help="lokal Preem prishistorik (.xls) i stället för nedladdning")
    args = ap.parse_args(argv)
    sys.stdout.reconfigure(encoding="utf-8")  # Windows-konsolen är cp1252 annars
    warnings.filterwarnings("ignore", message=".*xlrd.*")

    if args.preem:
        raw, _ = fetch_preem(args.preem)
    else:
        raw, _, hamtad, varning = fetch_preem_cached(force=True)
        if varning:
            print(f"Varning: {varning}")
    migrate_company_file()
    ctx = build_context(raw, load_company_prices(), date.today())
    print_summary(ctx)
    print(f"\nRapport: {write_report(ctx)}")


if __name__ == "__main__":
    main()
