#!/usr/bin/env python3
from __future__ import annotations

"""
Moodle HTML mentések deduplikálója.
Használat:
  1. Tedd a lementett .html oldalakat az `input_html/` mappába (almappákban is lehet).
  2. Futtasd: python3 dedup.py
"""

import hashlib
import html
import json
import re
from html.parser import HTMLParser
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
INPUT_DIR = BASE_DIR / "input_html"
OUT_JSON = BASE_DIR / "osszes_egyedi_kerdes.json"
OUT_MD = BASE_DIR / "osszes_egyedi_kerdes.md"
OUT_HTML = BASE_DIR / "osszes_egyedi_kerdes.html"


def clean_text(text: str) -> str:
    text = html.unescape(text)
    text = re.sub(r"\s+", " ", text).strip()
    return text


def strip_option_prefix(text: str) -> str:
    return re.sub(r"^[a-dA-D]\.\s*", "", text).strip()


class MoodleParser(HTMLParser):
    """Kinyeri a Moodle .que blokkokból a kérdés szövegét és a válaszlehetőségeket."""

    def __init__(self) -> None:
        super().__init__()
        self.questions = []
        self._in_que = False
        self._que_depth = 0
        self._in_qtext = False
        self._qtext_depth = 0
        self._in_answer = False
        self._answer_depth = 0
        self._in_opt = False
        self._opt_depth = 0
        self._current_qtext = []
        self._current_opts = []
        self._current_opt_buf = []
        self._skip_tags = {"script", "style"}
        self._skip_depth = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in self._skip_tags:
            self._skip_depth += 1
            return
        if self._skip_depth > 0:
            return

        attr_dict = dict(attrs)
        classes = set((attr_dict.get("class") or "").split())

        if tag == "div" and "que" in classes and not self._in_que:
            self._in_que = True
            self._que_depth = 1
            self._current_qtext = []
            self._current_opts = []
            return

        if not self._in_que:
            return

        if tag == "div":
            self._que_depth += 1

        if tag == "div" and "qtext" in classes and not self._in_qtext:
            self._in_qtext = True
            self._qtext_depth = 1
            return

        if self._in_qtext:
            if tag == "div":
                self._qtext_depth += 1
            return

        if tag == "div" and "answer" in classes and not self._in_answer:
            self._in_answer = True
            self._answer_depth = 1
            return

        if self._in_answer:
            if tag == "div":
                self._answer_depth += 1
            if (tag == "div" and ("r0" in classes or "r1" in classes)) or tag == "label":
                if not self._in_opt:
                    self._in_opt = True
                    self._opt_depth = 1
                    self._current_opt_buf = []
                    return
            if self._in_opt and tag in ("div", "label"):
                self._opt_depth += 1

    def handle_endtag(self, tag: str) -> None:
        if tag in self._skip_tags:
            self._skip_depth = max(0, self._skip_depth - 1)
            return
        if self._skip_depth > 0 or not self._in_que:
            return

        if self._in_qtext:
            if tag == "div":
                self._qtext_depth -= 1
                if self._qtext_depth == 0:
                    self._in_qtext = False

        if self._in_opt:
            if tag in ("div", "label"):
                self._opt_depth -= 1
                if self._opt_depth == 0:
                    opt_txt = clean_text("".join(self._current_opt_buf))
                    opt_txt = strip_option_prefix(opt_txt)
                    if opt_txt and opt_txt.lower() != "clear my choice":
                        self._current_opts.append(opt_txt)
                    self._in_opt = False

        if self._in_answer and tag == "div":
            self._answer_depth -= 1
            if self._answer_depth == 0:
                self._in_answer = False

        if tag == "div":
            self._que_depth -= 1
            if self._que_depth == 0:
                qtext = clean_text("".join(self._current_qtext))
                if qtext:
                    self.questions.append(
                        {
                            "question": qtext,
                            "options": self._current_opts,
                        }
                    )
                self._in_que = False

    def handle_data(self, data: str) -> None:
        if self._skip_depth > 0 or not self._in_que:
            return
        if self._in_qtext:
            self._current_qtext.append(data)
        elif self._in_opt:
            self._current_opt_buf.append(data)


def _norm_compare(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip().rstrip(".").lower()


def option_matches_answer(option: str, answer: str) -> bool:
    """Igaz, ha a válaszlehetőség megfelel a helyes válasznak (True/Igaz, False/Hamis egyezéssel is)."""
    if not answer:
        return False
    opt_n = _norm_compare(option)
    ans_n = _norm_compare(answer)
    if opt_n == ans_n:
        return True
    tf_pairs = {("true", "igaz"), ("igaz", "true"), ("false", "hamis"), ("hamis", "false")}
    return (opt_n, ans_n) in tf_pairs


def question_key(question: str) -> str:
    """Egyedi azonosító kulcs a normalizált kérdésszöveg alapján."""
    norm = re.sub(r"\s+", " ", question.replace("`", "")).strip().lower()
    return hashlib.sha256(norm.encode("utf-8")).hexdigest()[:16]


def load_existing_questions(json_path: Path) -> dict[str, dict]:
    """Betölti a korábban elmentett egyedi kérdéseket a JSON fájlból."""
    if not json_path.exists():
        return {}
    try:
        data = json.loads(json_path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return {}

    unique: dict[str, dict] = {}
    for item in data.get("questions", []):
        qtext = item.get("question")
        if not qtext:
            continue
        key = question_key(qtext)
        if key not in unique:
            entry = {
                "id": item.get("id", len(unique) + 1),
                "question": qtext,
                "options": list(item.get("options", [])),
                "sources": list(item.get("sources", [])),
            }
            if item.get("answer"):
                entry["answer"] = str(item["answer"])
            if item.get("note"):
                entry["note"] = str(item["note"])
            unique[key] = entry
    return unique


def write_outputs(items: list[dict]) -> None:
    """Kiírja a kérdésbankot JSON, Markdown és HTML formátumban."""
    OUT_JSON.write_text(
        json.dumps({"count": len(items), "questions": items}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    md_lines = [f"# Összegyűjtött egyedi kérdések ({len(items)} db)\n"]
    html_cards = []
    labels = ["a", "b", "c", "d", "e", "f"]

    for q in items:
        answer = q.get("answer", "")
        note = q.get("note", "")
        md_lines.append(f"**{q['id']}.** {q['question']}")
        opt_lis = []
        for idx, opt in enumerate(q.get("options", [])):
            prefix = labels[idx] if idx < len(labels) else str(idx + 1)
            is_correct = option_matches_answer(opt, answer)
            if is_correct:
                md_lines.append(f"- {prefix}. **{opt}** **(helyes)**")
                opt_lis.append(f"<li class='correct-opt'><strong>{prefix}.</strong> {html.escape(opt)}</li>")
            else:
                md_lines.append(f"- {prefix}. {opt}")
                opt_lis.append(f"<li><strong>{prefix}.</strong> {html.escape(opt)}</li>")
        if answer:
            md_lines.append(f"> **Helyes válasz:** {answer}")
        if note:
            md_lines.append(f"> ⚠️ {note}")
        md_lines.append("")

        opts_html = f"<ul>{''.join(opt_lis)}</ul>" if opt_lis else ""
        ans_html = (
            f"<div class='answer-box'><strong>Helyes válasz:</strong> {html.escape(answer)}</div>"
            if answer
            else ""
        )
        note_html = f"<div class='note-box'>⚠️ {html.escape(note)}</div>" if note else ""
        html_cards.append(
            f"<article class='card'><h3>{q['id']}. kérdés</h3>"
            f"<p>{html.escape(q['question'])}</p>"
            f"{opts_html}{ans_html}{note_html}</article>"
        )

    OUT_MD.write_text("\n".join(md_lines), encoding="utf-8")

    html_doc = f"""<!DOCTYPE html>
<html lang="hu"><head><meta charset="UTF-8"><title>Egyedi kérdések ({len(items)})</title>
<style>
  @page {{ size: A4; margin: 14mm; }}
  body {{ font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif; line-height: 1.45; color: #111827; max-width: 960px; margin: 0 auto; padding: 16px; }}
  .toolbar {{ display: flex; gap: 10px; align-items: center; flex-wrap: wrap; position: sticky; top: 0; background: #ffffff; padding: 10px 0; border-bottom: 1px solid #e5e7eb; margin-bottom: 14px; z-index: 10; }}
  .toolbar input {{ flex: 1; min-width: 220px; padding: 8px 10px; border: 1px solid #d1d5db; border-radius: 6px; font-size: 14px; }}
  .toolbar button {{ padding: 8px 12px; border: 1px solid #162a4d; background: #162a4d; color: #ffffff; border-radius: 6px; cursor: pointer; font-size: 14px; }}
  .toolbar button:hover {{ background: #1f3b6d; }}
  .card {{ border: 1px solid #d1d5db; border-radius: 6px; padding: 10px 12px; margin-bottom: 10px; break-inside: avoid; }}
  h3 {{ margin: 0 0 4px; color: #162a4d; font-size: 11pt; }}
  p {{ margin: 0 0 6px; font-weight: 500; }}
  ul {{ margin: 0; padding-left: 18px; }}
  li.correct-opt {{ background: #dcfce7; color: #14532d; font-weight: 600; border-radius: 4px; padding: 1px 4px; }}
  .answer-box {{ margin-top: 6px; padding: 5px 8px; background: #ecfdf5; border-left: 3px solid #10b981; color: #065f46; border-radius: 4px; font-size: 0.95em; }}
  .note-box {{ margin-top: 6px; padding: 5px 8px; background: #fffbeb; border-left: 3px solid #f59e0b; color: #92400e; border-radius: 4px; font-size: 0.9em; }}
  body.hide-answers .answer-box, body.hide-answers .note-box {{ display: none; }}
  body.hide-answers li.correct-opt {{ background: transparent; color: inherit; font-weight: normal; padding: 0; }}
  @media print {{ .toolbar {{ display: none; }} body {{ max-width: none; padding: 0; }} }}
</style></head>
<body>
<div class="toolbar">
  <input id="search" type="search" placeholder="Keresés kérdésben vagy válaszban..." aria-label="Keresés">
  <button id="toggle-answers" type="button">Válaszok elrejtése</button>
  <span id="visible-count">{len(items)} / {len(items)} kérdés</span>
</div>
<h1>Összegyűjtött egyedi kérdések ({len(items)} db)</h1>
{''.join(html_cards)}
<script>
  const searchInput = document.getElementById('search');
  const toggleBtn = document.getElementById('toggle-answers');
  const countSpan = document.getElementById('visible-count');
  const cards = Array.from(document.querySelectorAll('.card'));
  const total = cards.length;
  searchInput.addEventListener('input', () => {{
    const q = searchInput.value.trim().toLowerCase();
    let shown = 0;
    for (const c of cards) {{
      const match = !q || c.textContent.toLowerCase().includes(q);
      c.style.display = match ? '' : 'none';
      if (match) shown++;
    }}
    countSpan.textContent = shown + ' / ' + total + ' kérdés';
  }});
  toggleBtn.addEventListener('click', () => {{
    const hidden = document.body.classList.toggle('hide-answers');
    toggleBtn.textContent = hidden ? 'Válaszok mutatása' : 'Válaszok elrejtése';
  }});
</script>
</body></html>"""
    OUT_HTML.write_text(html_doc, encoding="utf-8")


def main() -> None:
    INPUT_DIR.mkdir(parents=True, exist_ok=True)
    html_files = sorted(
        list(INPUT_DIR.rglob("*.html")) + list(INPUT_DIR.rglob("*.htm"))
    )

    unique = load_existing_questions(OUT_JSON)
    existing_count = len(unique)

    if not html_files:
        print(f"Nincs .html fájl itt: {INPUT_DIR}")
        if existing_count:
            print(f"A meglévő adatbázisban továbbra is {existing_count} db egyedi kérdés található.")
        print("Mentsd el a Moodle oldalakat (Cmd+S -> Webpage, HTML Only) ebbe a mappába, majd futtasd újra!")
        return

    total_seen = 0
    next_id = max((q["id"] for q in unique.values()), default=0) + 1

    for path in html_files:
        content = path.read_text(encoding="utf-8", errors="replace")
        parser = MoodleParser()
        parser.feed(content)
        for item in parser.questions:
            total_seen += 1
            key = question_key(item["question"])
            if key not in unique:
                unique[key] = {
                    "id": next_id,
                    "question": item["question"],
                    "options": item["options"],
                    "sources": [path.name],
                }
                next_id += 1
            else:
                if not unique[key]["options"] and item["options"]:
                    unique[key]["options"] = item["options"]
                if path.name not in unique[key]["sources"]:
                    unique[key]["sources"].append(path.name)

    items = list(unique.values())
    new_added = len(items) - existing_count

    write_outputs(items)

    pct_600 = round(len(items) / 600 * 100, 1)
    print(f"Feldolgozott HTML fájlok: {len(html_files)} db")
    print(f"Fájlokban talált kérdés:  {total_seen} db")
    print(f"Újonnan hozzáadott:       {new_added} db")
    print(f"Összes egyedi kérdés:     {len(items)} db (~{pct_600}% a 600-as bankból)")
    print(f"Kimenetek:\n  - {OUT_MD}\n  - {OUT_HTML}\n  - {OUT_JSON}")


if __name__ == "__main__":
    main()
