#!/usr/bin/env python3
"""Scarica il PDF aggiornato del menù ordinario della Mensa ARDiS Udine Rizzi
e aggiorna menu_data.json e index.html.
"""

from __future__ import annotations

import datetime as dt
import html as html_lib
import json
import re
import subprocess
import tempfile
import urllib.request
from pathlib import Path

ARDIS_PAGE_URL = "https://www.ardis.fvg.it/contenuti.php?view=page&id=214"
ARDIS_BASE_URL = "https://www.ardis.fvg.it/"

MONTHS_IT = {
    "gennaio": 1,
    "febbraio": 2,
    "marzo": 3,
    "aprile": 4,
    "maggio": 5,
    "giugno": 6,
    "luglio": 7,
    "agosto": 8,
    "settembre": 9,
    "ottobre": 10,
    "novembre": 11,
    "dicembre": 12,
}

SHORT_MONTHS_IT = {
    1: "gen",
    2: "feb",
    3: "mar",
    4: "apr",
    5: "mag",
    6: "giu",
    7: "lug",
    8: "ago",
    9: "set",
    10: "ott",
    11: "nov",
    12: "dic",
}

CANONICAL_DAYS = {
    "lunedì": ("Lunedì", 0),
    "martedì": ("Martedì", 1),
    "mercoledì": ("Mercoledì", 2),
    "mercoled'": ("Mercoledì", 2),
    "giovedì": ("Giovedì", 3),
    "venerdì": ("Venerdì", 4),
}

DAY_PATTERN = re.compile(
    r"(lunedì|martedì|mercoledì|mercoled'|giovedì|venerdì)"
    r"(?:\s+(\d{1,2})\s+(" + "|".join(MONTHS_IT.keys()) + r")\s+(\d{4}))?",
    re.IGNORECASE,
)

LINE_ITEM_RE = re.compile(r"^\s*(NML|PF|C|V|M)\s+(.+?)\s*$")


def fetch_latest_rizzi_pdf_url() -> tuple[str, str]:
    req = urllib.request.Request(
        ARDIS_PAGE_URL, headers={"User-Agent": "Mozilla/5.0"}
    )
    with urllib.request.urlopen(req, timeout=20) as resp:
        page_html = resp.read().decode("utf-8", errors="replace")

    match = re.search(
        r"Mensa Rizzi Udine.*?<a\s+href=[\"']([^\"']+\.pdf)[\"'][^>]*>(.*?)</a>",
        page_html,
        re.IGNORECASE | re.DOTALL,
    )
    if not match:
        raise RuntimeError("Link PDF Mensa Rizzi Udine non trovato su ardis.fvg.it")

    rel_url = match.group(1)
    link_label = html_lib.unescape(re.sub(r"\s+", " ", match.group(2))).strip()
    full_url = (
        rel_url if rel_url.startswith("http") else ARDIS_BASE_URL + rel_url.lstrip("/")
    )
    return full_url, link_label


def infer_monday_from_label(link_label: str) -> dt.date:
    """Ricava il lunedì della settimana dal titolo del link (es. 'Menù 14 - 18 dicembre')."""
    today = dt.date.today()
    m = re.search(
        r"(\d{1,2})\s*[-–]\s*\d{1,2}\s+(" + "|".join(MONTHS_IT.keys()) + r")",
        link_label,
        re.IGNORECASE,
    )
    if m:
        start_day = int(m.group(1))
        month_num = MONTHS_IT[m.group(2).lower()]
        year = today.year
        # Gestione cambio anno (es. fine dicembre / inizio gennaio)
        if today.month == 12 and month_num == 1:
            year += 1
        elif today.month == 1 and month_num == 12:
            year -= 1
        return dt.date(year, month_num, start_day)
    # Fallback al lunedì della settimana corrente
    return today - dt.timedelta(days=today.weekday())


def parse_item(raw: str) -> dict | None:
    m = LINE_ITEM_RE.match(raw)
    if not m:
        return None
    line, name = m.group(1), m.group(2).strip()
    frozen = "*" in name
    name = re.sub(r"\s{2,}", " ", name.replace("*", "")).strip()
    return {"line": line, "name": name, "frozen": frozen}


def parse_pdf_text(text: str, pdf_url: str, link_label: str) -> dict:
    lines = text.splitlines()

    # Trova le posizioni delle colonne dall'intestazione PRIMI / SECONDI / CONTORNI
    primi_col = 14
    secondi_col = 75
    contorni_col = 145
    for ln in lines[:20]:
        if "PRIMI PIATTI" in ln and "SECONDI PIATTI" in ln and "CONTORNI" in ln:
            p_hdr = ln.index("PRIMI PIATTI")
            s_hdr = ln.index("SECONDI PIATTI")
            c_hdr = ln.index("CONTORNI")
            primi_col = max(14, p_hdr - 28)
            secondi_col = s_hdr - 30
            contorni_col = c_hdr - 35
            break

    # Raccogli le righe del menu (fino a SEMPRE PRESENTI)
    menu_rows = []
    for ln in lines:
        if "SEMPRE PRESENTI" in ln:
            break
        day_match = DAY_PATTERN.search(ln[:38])
        # Se il nome del giorno si estende leggermente oltre primi_col, sposta lo slice
        row_primi_col = max(primi_col, day_match.end()) if day_match else primi_col
        primi_slice = ln[row_primi_col:secondi_col]
        secondi_slice = ln[secondi_col:contorni_col]
        contorni_slice = re.sub(
            r"\s{6,}(?:(?:C|V|M|PF|NML)\s+(?:Linea|Minestra|Piatto|NutriMed).*|[a-zA-Z]{1,2})$",
            "",
            ln[contorni_col:],
        )

        p_item = parse_item(primi_slice)
        s_item = parse_item(secondi_slice)
        c_item = parse_item(contorni_slice)

        if p_item or s_item or c_item or day_match:
            menu_rows.append((day_match, p_item, s_item, c_item))

    inferred_monday = infer_monday_from_label(link_label)

    # Ogni giorno ha 5 righe (2 sopra la riga con la data, 1 sulla data, 2 sotto)
    days = []
    for idx, (day_match, _, _, _) in enumerate(menu_rows):
        if not day_match:
            continue
        raw_day = day_match.group(1).lower()
        day_name, weekday_offset = CANONICAL_DAYS[raw_day]

        if day_match.group(2) and day_match.group(3) and day_match.group(4):
            day_num = int(day_match.group(2))
            month_num = MONTHS_IT[day_match.group(3).lower()]
            year = int(day_match.group(4))
            date_obj = dt.date(year, month_num, day_num)
        else:
            date_obj = inferred_monday + dt.timedelta(days=weekday_offset)

        iso = date_obj.isoformat()
        short_date = f"{date_obj.day} {SHORT_MONTHS_IT[date_obj.month]}"

        start = max(0, idx - 2)
        end = min(len(menu_rows), idx + 3)
        primi, secondi, contorni = [], [], []
        for r in range(start, end):
            _, p, s, c = menu_rows[r]
            if p:
                primi.append(p)
            if s:
                secondi.append(s)
            if c:
                contorni.append(c)

        days.append(
            {
                "iso": iso,
                "dayName": day_name,
                "shortDate": short_date,
                "notice": None,
                "primi": primi,
                "secondi": secondi,
                "contorni": contorni,
            }
        )

    title_lines = [
        ln.strip() for ln in lines[:5] if ln.strip() and "PRIMI PIATTI" not in ln
    ]
    subtitle = " · ".join(title_lines[:2]) if title_lines else link_label

    return {
        "title": f"{subtitle} ({link_label})",
        "pdfUrl": pdf_url,
        "days": days,
    }


def main() -> None:
    pdf_url, link_label = fetch_latest_rizzi_pdf_url()
    print(f"Trovato PDF: {link_label} -> {pdf_url}")

    with tempfile.TemporaryDirectory() as tmp:
        pdf_path = Path(tmp) / "menu.pdf"
        req = urllib.request.Request(pdf_url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=30) as resp:
            pdf_path.write_bytes(resp.read())

        proc = subprocess.run(
            ["pdftotext", "-layout", str(pdf_path), "-"],
            capture_output=True,
            text=True,
            check=True,
        )
        menu_data = parse_pdf_text(proc.stdout, pdf_url, link_label)

    if not menu_data["days"]:
        raise RuntimeError("Nessun giorno estratto dal PDF: formato non riconosciuto")

    base_dir = Path(__file__).resolve().parent
    json_path = base_dir / "menu_data.json"
    json_path.write_text(
        json.dumps(menu_data, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(f"Salvato {json_path} ({len(menu_data['days'])} giorni)")

    index_path = base_dir / "index.html"
    if index_path.exists():
        html = index_path.read_text(encoding="utf-8")
        new_block = (
            "// __MENU_DATA_START__\n    const MENU_DATA = "
            + json.dumps(menu_data, ensure_ascii=False, indent=2)
            + ";\n    // __MENU_DATA_END__"
        )
        updated, count = re.subn(
            r"// __MENU_DATA_START__.*?// __MENU_DATA_END__",
            lambda _: new_block,
            html,
            count=1,
            flags=re.DOTALL,
        )
        if count == 1:
            index_path.write_text(updated, encoding="utf-8")
            print(f"Aggiornato {index_path}")


if __name__ == "__main__":
    main()
