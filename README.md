# Veckopris – daglig indikation

Preem meddelar varje fredag veckopriset per produkt för nästa leveransvecka. Priset räknas fram från
snittet av Rotterdamnoteringar **fredag–torsdag** veckan före. Det här programmet ger varje dag en
indikation på **vart nästa fredagsbesked är på väg**, per produkt, och skapar en intern rapport.

Rotterdamnoteringarna är inte öppna. Preems dagliga listpris följer däremot samma marknad med ungefär en
dags fördröjning, och det är öppet. Snittet av listpriset över noteringsdagarna ger därför en bra
indikation, som blir skarpare för varje dag i veckan.

## Kom igång

Kräver Python 3.11 eller senare.

**Windows (PowerShell):**

```powershell
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
.venv\Scripts\python prognos.py
```

**macOS / Linux:**

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python prognos.py
```

Resultatet hamnar i `output/rapport.html`. Öppna den i valfri webbläsare; den fungerar utan internet och kan
skrivas ut som PDF. Testerna körs med `.venv\Scripts\python -m pytest`.

## Era fredagspriser

Spara priserna i `data/fredagspriser.csv` i något av två format:

**Text** – enklast att fylla på varje fredag. Datumet är fredagsbeskedet (dd/mm), sedan en rad per produkt i
kr/m³ utan moms. `E10`/`E32` går bra som förkortning för eldningsoljorna.

```
03/07

Diesel B0: 10000,00
Diesel B7: 9900,00
HVO100: 19000,00
E10: 11000,00
E32: 11500,00
Bensin 95: 9000,00
Bensin 98: 9800,00
```

**Tabell** – kopiera `fredagspriser_mall.csv`; en rad per vecka där `vecka_fran` = måndagen då priset börjar
gälla (ÅÅÅÅ-MM-DD). Svenskt Excel (semikolon, decimalkomma) fungerar. Tomma celler är okej.

Med minst 8 veckor kalibreras indikationen mot era priser (hur stor del av förändringen som slår igenom och
exakt hur många dagars förskjutning som stämmer), och rapporten visar träffsäkerheten vecka för vecka.
Utan filen visas bara väntade förändringar.

**Mappen `data/` checkas aldrig in i git** – den innehåller era inköpspriser. Där sparas också Preems
bulkpriser från webben vid varje körning (`data/preem_bulk.csv`), så att ett veckopris som inte fyllts i kan
uppskattas.

## Vad rapporten visar

- **Nästa besked** och hur många av periodens 5 noteringsdagar som är kända.
- **Per produkt:** pris nu, väntad förändring, väntat nästa pris, troligt spann (8 av 10 gånger har utfallet
  hamnat inom det i test mot historiken) och riktning. Förändring under ±50 kr/m³ räknas som oförändrat.
- **Graf:** dagligt listpris för diesel med periodsnitten som styr fredagsbeskeden.
- **Träffsäkerhet:** indikationen på tisdag och torsdag mot verkligt besked, per produkt.

## Så räknas det

| Produkt | Följer Preems dagliga listpris för |
|---|---|
| Diesel B0, B7, B0 färgad, Eldningsolja E10, E32 | Diesel |
| HVO100 | HVO100 |
| Bensin 95 / 98 | 95 / 98 oktan |

1. Noteringsdagarna (fre, mån–tors) kopplas till listpriset nästa vardag.
2. Snittet av listpriset (utan moms, i kr/m³) över periodens dagar jämförs med förra periodens snitt.
   Dagar som inte inträffat än antas ligga kvar på senaste pris.
3. Skillnaden × genomslag läggs på nuvarande veckopris.
4. Spannet kommer från hur mycket de okända dagarna har ändrat snittet det senaste året, plus skillnaden mellan
   listpris och ert pris.

Avtalets fasta delar (tillägg i USD, vintertillägg, 1 500 SEK, rabatt) påverkar inte förändringen från vecka
till vecka och behövs därför inte i programmet.

## Begränsningar

- **Skatteändringar** rensas bort automatiskt: varje 1 januari och 1 juli, plus månadsskiften där 95 och 98 ändras
  exakt lika mycket (minst 0,30 kr/l), som 2026-05-01 och 2026-10-01. Prishoppet den dagen tas bort. Rör sig
  marknaden kraftigt just den dagen blir rensningen något fel. Om ert pris för en produkt delvis följer med i en
  skatteändring (som Diesel B0 vecka 40) blir indikationen fel den veckan.
- **Byte mellan sommar- och vinterkvalitet** syns inte i indikationen.
- **B7** följer diesel; RME-andelen ingår inte.
- **HVO100** finns bara i Preems prishistorik, som uppdateras med några dagars fördröjning. Indikationen för
  HVO100 är därför ofta osäkrare (färre kända dagar).
- Om Preem ändrar sin webbsida kan nedladdningen sluta fungera. Ladda då ner prishistoriken manuellt från
  [preem.se/foretag/listpriser](https://www.preem.se/foretag/listpriser/) och kör
  `python prognos.py --preem fil.xls`.

Indikationen är en statistisk uppskattning, inte ett besked.
