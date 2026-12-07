# Veckopris – daglig indikation

Preem meddelar varje fredag veckopriset per produkt för nästa leveransvecka. Priset räknas fram från
snittet av Rotterdamnoteringar **fredag–torsdag** veckan före. Det här programmet ger varje dag en
indikation på **vart nästa fredagsbesked är på väg**, per produkt, och skapar en intern rapport.

Rotterdamnoteringarna är inte öppna. Preems dagliga listpris följer däremot samma marknad med ungefär en
dags fördröjning, och det är öppet. Snittet av listpriset över noteringsdagarna ger därför en bra
indikation, som blir skarpare för varje dag i veckan.

## Använda appen

### Första gången

1. Installera Python 3.12 eller senare från [python.org](https://www.python.org/downloads/). Kryssa i
   **"Add python.exe to PATH"** i installationen.
2. Hämta programmet: `git clone https://github.com/n00rp/dieselprognos.git`
3. Dubbelklicka på **`Starta.bat`** i mappen. Första gången installeras det som behövs (en minut).

### Varje dag

Dubbelklicka på `Starta.bat`. Webbläsaren öppnas med appen; svarta fönstret som öppnas samtidigt ska stå
kvar så länge appen används (stäng det för att avsluta). Appen nås bara från den egna datorn.

- **Indikation** – vart nästa fredagsbesked är på väg, per produkt. Preems priser hämtas automatiskt en
  gång per dag; **Uppdatera** hämtar på nytt. **Öppna rapportfil** visar `output/rapport.html`, en
  fristående kopia som går att skicka eller skriva ut som PDF.
- **Veckans pris** – när Preems besked kommit på fredagen: välj datumet, fyll i priserna (kr/m³ utan moms),
  **Spara**. Indikationen räknas om direkt.
- **Historik** – alla inlagda fredagspriser i en tabell och graf. **Ändra** och **Ta bort** rättar fel.

Om Preem ändrar sin webbplats och hämtningen slutar fungera: ladda ner prishistoriken (.xls) från
[preem.se/foretag/listpriser](https://www.preem.se/foretag/listpriser/) och välj **Ladda upp prishistorik**.

### Om något krånglar

- **Fönstret säger "Hittade inte Python"** – installera Python (se ovan) och kryssa i "Add python.exe to PATH".
- **"Kunde inte spara – stäng fredagspriser.csv i Excel"** – filen är öppen i ett annat program. Stäng den och
  spara igen.
- **"CERTIFICATE_VERIFY_FAILED"** – jobbnätverket granskar krypterad trafik med ett eget certifikat. Appen
  använder Windows certifikat och klarar det från version med `truststore` i `requirements.txt`; kör `git pull`
  och starta om med `Starta.bat` (paketen installeras automatiskt). Kvarstår felet: ladda upp prishistoriken
  för hand (se ovan) och be IT kontrollera att företagscertifikatet finns i Windows certifikatarkiv.
- **Gul ruta "Kunde inte hämta från Preem"** – ingen internetanslutning eller Preems sida svarar inte. Appen visar
  då senast hämtade data; tryck **Uppdatera** senare, eller ladda upp prishistoriken för hand.
- **Appen svarar inte** – stäng det svarta fönstret och dubbelklicka på `Starta.bat` igen.
- **Startar `Starta.bat` när appen redan är igång** öppnas bara webbläsaren.

Appen kan stå igång hela dagen och över natten; indikationen hämtar nya priser automatiskt när datumet byts.

### Nya versioner

Kör `git pull` i mappen och starta som vanligt. `Starta.bat` installerar om paket om det behövs.

**Mappen `data/` checkas aldrig in i git** – där ligger era inköpspriser (`fredagspriser.csv`) och Preems
data. Ta gärna en kopia av den ibland.

## För utvecklare

Kommandoraden fungerar som tidigare (Python 3.12+):

```bash
python -m venv .venv
```
```bash
.venv\Scripts\python -m pip install -r requirements.txt
```
```bash
.venv\Scripts\python prognos.py
```

Skriver `output/rapport.html`. Testerna körs med `.venv\Scripts\python -m pytest`.

`data/fredagspriser.csv` kan också skrivas för hand, antingen i tabellformat (`fredagspriser_mall.csv`, en rad
per vecka där `vecka_fran` = måndagen priset börjar gälla; svenskt Excel fungerar) eller i textformat –
datumet är fredagsbeskedet:

```
03/07

Diesel B0: 10000,00
E10: 11000,00
Bensin 95: 9000,00
```

Textformatet konverteras till tabellformat när appen startar (originalet sparas som
`data/fredagspriser_original.txt`). Med minst 8 veckor kalibreras indikationen mot era priser och rapporten
visar träffsäkerheten vecka för vecka.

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
