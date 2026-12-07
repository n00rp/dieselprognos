"""Lokal app för veckopris-indikationen: python app.py (eller dubbelklicka Starta.bat).

Öppnar http://127.0.0.1:8765 med flikarna Indikation, Veckans pris och Historik. Appen nås bara från
den egna datorn. Priserna sparas i data/ och följer aldrig med till git.
"""
import json
import math
import os
import socket
import sys
import threading
import warnings
import webbrowser
from datetime import date
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import numpy as np
import pandas as pd

import prognos

PORT = 8765
MAX_UPLOAD = 20 * 1024 * 1024
MIN_PRICE, MAX_PRICE = 1_000, 100_000


def clean(obj):
    """JSON-säkert: NaN/inf → null, numpy-tal → Python-tal."""
    if isinstance(obj, dict):
        return {k: clean(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [clean(v) for v in obj]
    if isinstance(obj, (np.bool_, bool)):
        return bool(obj)
    if isinstance(obj, (np.integer,)):
        return int(obj)
    if isinstance(obj, (float, np.floating)):
        return None if math.isnan(obj) or math.isinf(obj) else float(obj)
    return obj


def _parse_friday(text):
    try:
        friday = pd.Timestamp(str(text).strip())
    except ValueError:
        raise ValueError("Ogiltigt datum – använd formatet ÅÅÅÅ-MM-DD.") from None
    if friday.day_of_week != 4:
        raise ValueError(f"{friday:%Y-%m-%d} är ingen fredag – ange datumet för Preems fredagsbesked.")
    return friday


def _parse_price(product, value):
    if value is None or str(value).strip() == "":
        return np.nan
    try:
        price = prognos._num(str(value))
    except ValueError:
        raise ValueError(f"Ogiltigt pris för {product}: \"{value}\".") from None
    if not MIN_PRICE <= price <= MAX_PRICE:
        raise ValueError(f"Priset för {product} ({value}) verkar orimligt – ange kr/m³ utan moms, "
                         f"mellan {MIN_PRICE:,} och {MAX_PRICE:,}.".replace(",", " "))
    return price


class App:
    def __init__(self, today=None):
        self.today = today
        self.lock = threading.RLock()  # spara → räkna om tar låset igen
        self._raw = self._fetched = self._day = None
        self._ctx = self._file_stamp = None

    def _today(self):
        return pd.Timestamp(self.today or date.today())

    @staticmethod
    def _stamp():
        f = prognos.COMPANY_FILE
        return f.stat().st_mtime_ns if f.exists() else None

    def _recompute(self):
        self._file_stamp = self._stamp()
        ctx = prognos.build_context(self._raw, prognos.load_company_prices(), self._today())
        prognos.write_report(ctx)
        self._ctx = {**ctx, "hamtad": self._fetched[0], "varning": self._fetched[1], "app": True}

    def indikation(self, force=False):
        with self.lock:
            today = self._today().date()
            if self._raw is None or force or self._day != today:  # appen kan stå igång över natten
                raw, _, hamtad, varning = prognos.fetch_preem_cached(force=force, today=today)
                self._raw, self._fetched, self._day = raw, (hamtad, varning), today
                self._ctx = None
            if self._ctx is None or self._file_stamp != self._stamp():  # filen kan bytas ut för hand
                self._recompute()
            return self._ctx

    def priser(self):
        df = prognos.load_company_prices()
        weeks = []
        for v, row in df.sort_index(ascending=False).iterrows():
            friday = v - pd.Timedelta(days=3)
            weeks.append({"fredag": f"{friday:%Y-%m-%d}", "vecka_fran": f"{v:%Y-%m-%d}",
                          "priser": {p: (None if p not in row or pd.isna(row[p]) else float(row[p]))
                                     for p in prognos.PRODUCTS},
                          "varning": None if v.day_of_week == 0 else "vecka_fran är inte en måndag"})
        return {"produkter": list(prognos.PRODUCTS), "veckor": weeks, "fil": str(prognos.COMPANY_FILE)}

    def _after_change(self):
        try:
            self.indikation()  # hämtar Preem-data (dagscache) om det behövs
            self._recompute()  # och skriver om rapporten med de nya priserna
        except Exception as e:  # ingen/trasig Preem-data: priset är ändå sparat
            print(f"Varning: indikationen kunde inte räknas om ({e}).")
        return self.priser()

    def spara_vecka(self, body):
        friday = _parse_friday(body.get("fredag", ""))
        given = body.get("priser") or {}
        row = {p: _parse_price(p, given.get(p)) for p in prognos.PRODUCTS}
        if all(np.isnan(v) for v in row.values()):
            raise ValueError("Fyll i minst ett pris.")
        with self.lock:
            df = prognos.load_company_prices()
            df = df.reindex(columns=list(dict.fromkeys([*df.columns, *prognos.PRODUCTS])))
            df.loc[friday + pd.Timedelta(days=3)] = pd.Series(row)
            prognos.save_company_prices(df)
            return self._after_change()

    def ta_bort_vecka(self, fredag):
        week = _parse_friday(fredag) + pd.Timedelta(days=3)
        with self.lock:
            df = prognos.load_company_prices()
            if week not in df.index:
                raise KeyError(f"Ingen vecka med besked {fredag}.")
            prognos.save_company_prices(df.drop(index=week))
            return self._after_change()

    def ladda_upp_preem(self, data):
        prognos.store_preem_upload(data)
        with self.lock:
            self._raw = None
        return self.indikation()

    def oppna_rapport(self):
        prognos.OUTPUT.mkdir(exist_ok=True)
        os.startfile(prognos.OUTPUT)  # Windows: öppnar mappen i Utforskaren


def make_server(port=PORT, the_app=None):
    the_app = the_app or App()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):  # tyst konsol
            pass

        def _send(self, status, payload, ctype="application/json; charset=utf-8"):
            body = payload if isinstance(payload, bytes) else json.dumps(clean(payload), ensure_ascii=False,
                                                                         allow_nan=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _allowed(self, write=False):
            port = self.server.server_port
            # Ändringar kräver X-Veckopris-huvudet: andra webbsidor kan skicka enkla POST till localhost men
            # inte med egna huvuden utan en förfrågan i förväg (OPTIONS), som den här servern nekar.
            if self.headers.get("Host") in (f"127.0.0.1:{port}", f"localhost:{port}") and                     (not write or self.headers.get("X-Veckopris") == "1"):
                return True
            self._send(403, {"fel": "Appen kan bara användas från den här datorn."})
            return False

        def _body(self):
            n = int(self.headers.get("Content-Length") or 0)
            if n > MAX_UPLOAD:
                raise ValueError("Filen är för stor.")
            return self.rfile.read(n)

        def _run(self, fn):
            try:
                self._send(200, fn())
            except ValueError as e:
                self._send(400, {"fel": str(e)})
            except KeyError as e:
                self._send(404, {"fel": e.args[0]})
            except Exception as e:  # visas i appen i stället för att servern dör
                self._send(500, {"fel": f"Något gick fel: {e}"})

        def do_GET(self):
            if not self._allowed():
                return
            if self.path == "/":
                html = prognos.TEMPLATE.read_text(encoding="utf-8").replace("__DATA__", "null", 1)
                self._send(200, html.encode("utf-8"), "text/html; charset=utf-8")
            elif self.path == "/api/indikation":
                self._run(the_app.indikation)
            elif self.path == "/api/priser":
                self._run(the_app.priser)
            else:
                self._send(404, {"fel": "Okänd adress."})

        def do_POST(self):
            if not self._allowed(write=True):
                return
            if self.path == "/api/uppdatera":
                self._run(lambda: the_app.indikation(force=True))
            elif self.path == "/api/priser":
                self._run(lambda: the_app.spara_vecka(json.loads(self._body() or b"{}")))
            elif self.path == "/api/preem-fil":
                self._run(lambda: the_app.ladda_upp_preem(self._body()))
            elif self.path == "/api/oppna-rapport":
                self._run(lambda: the_app.oppna_rapport() or {})
            else:
                self._send(404, {"fel": "Okänd adress."})

        def do_DELETE(self):
            if not self._allowed(write=True):
                return
            if self.path.startswith("/api/priser/"):
                self._run(lambda: the_app.ta_bort_vecka(self.path.rsplit("/", 1)[1]))
            else:
                self._send(404, {"fel": "Okänd adress."})

    return ExclusiveServer(("127.0.0.1", port), Handler)


class ExclusiveServer(ThreadingHTTPServer):
    """Porten får bara ha en server: annars startar en andra Starta.bat en app till bredvid den första."""
    allow_reuse_address = False
    daemon_threads = True

    def server_bind(self):
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):  # Windows
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    warnings.filterwarnings("ignore", message=".*xlrd.*")
    url = f"http://127.0.0.1:{PORT}"
    if prognos.migrate_company_file():
        print("Fredagspriserna konverterades till tabellformat (originalet sparat i data/).")
    try:
        server = make_server()
    except OSError:
        print(f"Appen körs redan – öppnar {url}")
        webbrowser.open(url)
        return
    print(f"Veckopris-appen körs på {url}\nStäng det här fönstret för att avsluta appen.")
    threading.Timer(0.5, webbrowser.open, [url]).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
