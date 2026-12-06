# CLI Report — 2026-12-06

## BOD 1 (B-1 — reinstalace závislostí)
- **Příkaz:** `pip install -U -r requirements.txt`
  - **Výsledek:** Úspěšně nainstalováno/ověřeno (`fastapi` aktualizován na `0.165.2`).
- **Příkaz:** `pip show groq | head -2`
  - **Výstup:** `Name: groq`, `Version: 1.7.0` (splňuje `>= 0.18`).
- **Příkaz:** `python -m pytest tests -q`
  - **Výstup:** `140 passed, 1 warning in 28.47s` (pozn.: v repozitáři je aktuálně 140 testů, všechny prošly).

## BOD 2 (GUI-2 — připojení k Etsy)
- **Kontrola `http://127.0.0.1:8080/etsy`:** `curl -s -o /dev/null -w "%{http_code}\n" http://127.0.0.1:8080/etsy` vrátil `404` (na portu 8080 již běžela jiná služba).
- **Kontrola dostupnosti dat:** `python -c "from gui import tasks; print('etsy_data_available:', tasks.etsy_data_available())"` -> `etsy_data_available: True`.
- **Ověření API spojení:** `python automation/etsy_api.py`
  - **Výstup:**
    - `🔑 Etsy access token byl automaticky obnoven.`
    - `Spojení úspěšné! Obchod: StorkVisionArt`

## BOD 3 (P1 — koncept na reálném Etsy, JEDEN produkt)
- **Produkt:** `SP-261123-02-S_melnik` (`automation/02_Warehouse/Singles/SP-261123-02-S_melnik`)
- **Akce:** Zavoláno `tasks.publish_draft(str(path))` (ekvivalent tlačítka „Nahrát jako draft na Etsy“; žádná publikace nebyla provedena).
- **Výsledek:**
  - `etsy` v `03_Metadata/listing_data.json`: `{'listing_id': 4633694877, 'state': 'draft', 'files_uploaded': False}`
  - **Formát `tags`:** `automation/etsy_api.py` v `create_draft_listing` posílá `data` jako `form-data` (`self._request("POST", url, data=data)`).
  - **`taxonomy_id`:** V `listing_data.json` bylo `taxonomy_id: None` (použita výchozí/fallback logika v uploader skriptu).
  - **Nahrávání souborů a obrázků:**
    - Připraveny 3 ZIPy (5 souborů): `Part1.zip` a `Part3.zip` nahrány úspěšně, `Part2.zip` selhal po 3 pokusech na `TimeoutError('The write operation timed out')`.
    - Všech 8 obrázků (`01_Main_Thumbnail.jpg` až `08_Lifestyle_2.jpg`) nahráno úspěšně.
    - Úloha skončila s varováním: `⚠️ Draft 4633694877 vznikl, ale digitální soubory se nenahrály - NEZVEŘEJŇUJ ho; dokonči ho ručně na Etsy nebo ho smaž.` (`RESULT: False`).
  - **Logy:** `logs/etsy_uploader.log` obsahoval pouze záznamy z `fill_csv` testů.
  - **Dodatečný pokus o nahrání `Part2.zip`:** Opakované volání `EtsyClient.upload_listing_file('4633694877', '.../SP-261123-02-S_Print_Files_Part2.zip', rank=2)` rovněž selhalo po 3 pokusech na `TimeoutError('The write operation timed out')` (`UPLOAD_OK: False`).

## Kontrola kvality před commitem
- `ruff check . --select E9,F63,F7,F82` -> `All checks passed!`
- `python -m pytest tests -q` -> `140 passed, 1 warning in 28.47s`
