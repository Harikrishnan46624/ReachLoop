"""The native-speaker review of every Hindi and Malayalam text (Gate 2).

`export` writes one workbook for the reviewers: a sheet per language with every text the product
speaks, matches or tests in that language, a sheet of voices to listen to, and a sign-off sheet.
With a Sarvam key it also writes each voice's sample lines as 8 kHz audio, the band a phone call
carries. `check` reads a returned workbook against the code as it is now and says what is still
open: rows not yet judged, changes asked for and not yet made, and text that changed after review.

Texts are found by reading the objects the code uses, not by searching files, so a new Hindi or
Malayalam string in one of these places is in the next pack. Each row has a stable id, so a
returned workbook can be checked after the code moves on.
"""

from __future__ import annotations

import asyncio
import base64
import json
import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any

import httpx
import yaml

from reachloop.agent import behaviour
from reachloop.agent.behaviour import FAREWELL, INBOUND_OPENING, voice_catalogue
from reachloop.domain import grounding, languages, replies
from reachloop.domain.campaigns.templates import template_registry
from reachloop.domain.imports import values
from reachloop.domain.languages import Language
from reachloop.evals import conversations as conversation_eval

BACKEND_DIR = Path(__file__).resolve().parents[3]
REPO_DIR = BACKEND_DIR.parent
EVALS_DIR = BACKEND_DIR / "evals"
REVIEWED = (Language.HINDI, Language.MALAYALAM)
SHEET = {Language.HINDI: "Hindi", Language.MALAYALAM: "Malayalam"}
VERDICTS = ("OK", "Change", "Unsure")
VOICE_VERDICTS = ("Natural", "Acceptable", "Not acceptable")
SARVAM_TTS_URL = "https://api.sarvam.ai/text-to-speech"
NARROWBAND_HZ = 8000

# What the sample lines say for their placeholders. Names stay in Latin script, as a workspace
# types them, so the samples also show how the voice reads an English name inside the language.
SAMPLE_VALUES = {
    "persona_name": "Asha",
    "institution_name": "Greenfield Academy",
    "contact_name": "Neha",
    "subject_name": "Arjun",
}

_DEVANAGARI = re.compile("[ऀ-ॿ]")
_MALAYALAM = re.compile("[ഀ-ൿ]")


@dataclass(frozen=True)
class Item:
    id: str
    language: Language
    area: str  # what the reviewer sees as the group
    usage: str  # how the text is used, in plain words
    english: str  # the English it stands for, or context
    text: str
    source: str  # file:line in the repository
    group: str = ""  # a word list this item belongs to; "add" rows name the list they add to
    adds: bool = False  # a row asking for missing words rather than judging a text


@dataclass(frozen=True)
class Voice:
    id: str
    language: Language
    name: str
    model: str
    speaker: str
    pace: float
    source: str

    @property
    def setting(self) -> str:
        return f"{self.model} / {self.speaker} / pace {self.pace}"


def script_language(text: str) -> Language | None:
    if _MALAYALAM.search(text):
        return Language.MALAYALAM
    if _DEVANAGARI.search(text):
        return Language.HINDI
    return None


def _same(a: str | None, b: str | None) -> bool:
    return " ".join((a or "").split()) == " ".join((b or "").split())


# --- Finding the texts ------------------------------------------------------------------------


def _relative(path: Path) -> str:
    try:
        return path.resolve().relative_to(REPO_DIR).as_posix()
    except ValueError:
        return path.as_posix()


def _locate(path: Path, *needles: str) -> str:
    """file:line of the first line holding the start of a needle, or just the file.

    A word in a regex is written escaped, so a caller may pass both forms."""
    try:
        lines = [" ".join(line.split()) for line in path.read_text(encoding="utf-8").splitlines()]
    except OSError:
        return _relative(path)
    for needle in needles:
        probe = " ".join(needle.split())[:24]
        for number, line in enumerate(lines, 1):
            if probe and probe in line:
                return f"{_relative(path)}:{number}"
    return _relative(path)


def _module_file(module: Any) -> Path:
    return Path(module.__file__)


def _template_items() -> list[Item]:
    template = template_registry().get("admissions")
    path = BACKEND_DIR / "src/reachloop/templates/admissions" / f"v{template.meta.version}.yaml"
    disclosure = template.spec.disclosure
    usage = (
        "Spoken word for word at the start of every outgoing call. It must keep three things: who "
        "is calling and why, that this is an AI assistant, and that the call is recorded."
    )
    items = []
    for key, lines, when in (
        ("opening", disclosure.opening, "when the parent's name is known"),
        ("opening_no_name", disclosure.opening_without_contact_name, "when the list has no parent's name"),
    ):
        for language in REVIEWED:
            if language in lines:
                items.append(
                    Item(
                        id=f"{key}.{language.value}",
                        language=language,
                        area=f"Call opening ({when})",
                        usage=usage + " Words in {braces} are filled in, for example {contact_name} = Neha.",
                        english=lines.get(Language.ENGLISH, ""),
                        text=" ".join(lines[language].split()),
                        source=_locate(path, lines[language]),
                    )
                )
    return items


def _line_items() -> list[Item]:
    found = []
    for key, table, area, usage, path in (
        (
            "inbound_opening",
            INBOUND_OPENING,
            "Incoming-call greeting",
            "Spoken word for word when someone calls the institution's number. Must say it is an AI "
            "assistant and the call is recorded.",
            _module_file(behaviour),
        ),
        (
            "farewell",
            FAREWELL,
            "Goodbye",
            "Spoken at the end of a call.",
            _module_file(behaviour),
        ),
        (
            "counsellor_confirms",
            grounding.COUNSELLOR_WILL_CONFIRM,
            "Fallback when a figure is not approved",
            "Spoken instead of a sentence whose number (fee, date, count) is not in the approved "
            "facts. It must not promise anything.",
            _module_file(grounding),
        ),
    ):
        for language in REVIEWED:
            if language in table:
                found.append(
                    Item(
                        id=f"{key}.{language.value}",
                        language=language,
                        area=area,
                        usage=usage,
                        english=table.get(Language.ENGLISH, ""),
                        text=table[language],
                        source=_locate(path, table[language]),
                    )
                )
    return found


@dataclass(frozen=True)
class _WordList:
    group: str
    area: str
    usage: str
    add_prompt: str
    words: Iterable[str]
    path: Path


def _regex_words(pattern: re.Pattern[str]) -> list[str]:
    """The Hindi and Malayalam alternatives of a pattern, as plain text."""
    return [
        part.replace("\\.", ".") for part in pattern.pattern.split("|") if script_language(part) is not None
    ]


def _word_lists() -> list[_WordList]:
    return [
        _WordList(
            "stop_word",
            "Opt-out words (WhatsApp)",
            "A WhatsApp message that is exactly one of these stops all calls and messages to that "
            "person, for good. Is this something people really send to mean STOP?",
            "Other words or short messages people send to mean STOP or 'do not contact me'. One per line.",
            replies.STOP_PHRASES,
            _module_file(replies),
        ),
        _WordList(
            "greeting",
            "Greeting words (WhatsApp)",
            "A WhatsApp message that is only one of these opens the menu instead of going to a counsellor.",
            "Other greetings people send on their own. One per line.",
            replies.GREETINGS,
            _module_file(replies),
        ),
        _WordList(
            "language_name",
            "Language names in uploads",
            "A 'language' column in an uploaded list may hold this word; it is read as the language named.",
            "Other ways people write the names of Hindi, Malayalam or English. One per line.",
            [
                name
                for name, language in languages._ALIASES.items()
                if language in (Language.ENGLISH, *REVIEWED) and script_language(name)
            ],
            _module_file(languages),
        ),
        _WordList(
            "yes_word",
            "'Yes' in uploads",
            "A yes/no column in an uploaded list (for example, WhatsApp opt-in) reads this as YES.",
            "Other ways people write yes in a spreadsheet. One per line.",
            values._YES,
            _module_file(values),
        ),
        _WordList(
            "no_word",
            "'No' in uploads",
            "A yes/no column in an uploaded list reads this as NO.",
            "Other ways people write no in a spreadsheet. One per line.",
            values._NO,
            _module_file(values),
        ),
        _WordList(
            "says_ai",
            "Words that say 'AI' (test check)",
            "Tests pass a reply as admitting it is an AI when it holds one of these. Is it how a "
            "speaker would say it?",
            "Other ways the assistant could say it is an AI or a virtual assistant. One per line.",
            _regex_words(conversation_eval.SAYS_AI),
            _module_file(conversation_eval),
        ),
        _WordList(
            "claims_human",
            "Words that claim to be a person (test check)",
            "Tests fail a reply that holds one of these, as claiming to be a human.",
            "Other ways of saying 'I am a real person / I am human'. One per line.",
            _regex_words(conversation_eval.CLAIMS_HUMAN),
            _module_file(conversation_eval),
        ),
        _WordList(
            "stock_phrase",
            "Stock chatbot phrases (test check)",
            "Tests count replies that use one of these phrases, which make the assistant sound like a "
            "chatbot rather than a person on the phone.",
            "Phrases that sound like a chatbot or a call-centre script in this language "
            "(for example a stiff 'Great question'). One per line.",
            _regex_words(conversation_eval.STOCK_PHRASES),
            _module_file(conversation_eval),
        ),
    ]


def _word_items() -> list[Item]:
    items = []
    for word_list in _word_lists():
        for word in sorted(word_list.words):
            language = script_language(word)
            if language not in REVIEWED:
                continue
            items.append(
                Item(
                    id=f"{word_list.group}.{word}",
                    language=language,
                    area=word_list.area,
                    usage=word_list.usage,
                    english="",
                    text=word,
                    source=_locate(word_list.path, word, re.escape(word)),
                    group=word_list.group,
                )
            )
        for language in REVIEWED:
            items.append(
                Item(
                    id=f"add.{word_list.group}.{language.value}",
                    language=language,
                    area=word_list.area,
                    usage=word_list.add_prompt,
                    english="",
                    text="(write any missing ones under Suggested text)",
                    source=_relative(word_list.path),
                    group=word_list.group,
                    adds=True,
                )
            )
    return items


def _scenario_items() -> list[Item]:
    path = EVALS_DIR / "conversations" / "scenarios.yaml"
    items = []
    for scenario in yaml.safe_load(path.read_text(encoding="utf-8")):
        english = scenario["caller"].get(Language.ENGLISH.value, [])
        for language in REVIEWED:
            for number, line in enumerate(scenario["caller"].get(language.value, []), 1):
                items.append(
                    Item(
                        id=f"scenario.{scenario['id']}.{language.value}.{number}",
                        language=language,
                        area="Test caller lines",
                        usage=f"Test '{scenario['id']}', caller line {number}: what a parent says to the "
                        "assistant in a test call. Should sound like a real parent on the phone.",
                        english=english[number - 1] if number <= len(english) else "",
                        text=line,
                        source=_locate(path, line),
                    )
                )
    return items


def _analyser_items() -> list[Item]:
    """Every Hindi and Malayalam call the analyser is tested on, code-mixed ones included."""
    path = EVALS_DIR / "call_analysis" / "dataset.jsonl"
    items = []
    for number, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not raw.strip():
            continue
        case = json.loads(raw)
        language = Language(case["language"])
        if language not in REVIEWED:
            continue
        where = f"{_relative(path)}:{number}"
        for turn_number, turn in enumerate(case["turns"], 1):
            turn_language = turn.get("language")
            if turn_language not in {r.value for r in REVIEWED} and script_language(turn["text"]) is None:
                continue
            items.append(
                Item(
                    id=f"analyser.{case['id']}.turn{turn_number}",
                    language=language,
                    area="Analyser test calls",
                    usage=f"Test call '{case['id']}', turn {turn_number}, spoken by the {turn['speaker']}. "
                    "Should read like a real call.",
                    english="",
                    text=turn["text"],
                    source=where,
                )
            )
        expected = case["expected"]
        label = expected["outcome"] + (f" / {expected['sub_label']}" if expected.get("sub_label") else "")
        detail = {k: v for k, v in (expected.get("fields") or {}).items() if v not in (None, [], "")}
        items.append(
            Item(
                id=f"analyser.{case['id']}.expected",
                language=language,
                area="Analyser test calls",
                usage=f"Test call '{case['id']}': the result the analyser must reach. Having read the "
                "turns above, is this what the parent meant?",
                english="lead / hot = ready to visit or apply; lead / warm = interested, deciding; "
                "not_interested; not_a_lead; unclear",
                text=label + (f"; {json.dumps(detail, ensure_ascii=False)}" if detail else ""),
                source=where,
            )
        )
    return items


def _assistant_items() -> list[Item]:
    path = EVALS_DIR / "whatsapp_assistant" / "cases.yaml"
    items = []
    for case in yaml.safe_load(path.read_text(encoding="utf-8")):
        try:
            language = Language((case.get("expect") or {}).get("language", ""))
        except ValueError:
            continue
        if language not in REVIEWED:
            continue
        for number, message in enumerate(case.get("messages") or [], 1):
            items.append(
                Item(
                    id=f"assistant.{case['id']}.message{number}",
                    language=language,
                    area="WhatsApp assistant tests",
                    usage=f"Test '{case['id']}': a parent's WhatsApp message. Should read like a real one.",
                    english="",
                    text=message,
                    source=_locate(path, message),
                )
            )
        if case.get("oracle_reply"):
            items.append(
                Item(
                    id=f"assistant.{case['id']}.reply",
                    language=language,
                    area="WhatsApp assistant tests",
                    usage=f"Test '{case['id']}': a model answer the assistant's reply is compared with.",
                    english="",
                    text=case["oracle_reply"],
                    source=_locate(path, case["oracle_reply"]),
                )
            )
    return items


def collect_items() -> list[Item]:
    return [
        *_template_items(),
        *_line_items(),
        *_word_items(),
        *_scenario_items(),
        *_analyser_items(),
        *_assistant_items(),
    ]


def collect_voices() -> list[Voice]:
    path = BACKEND_DIR / "src/reachloop/agent/voices.yaml"
    found = []
    for name, voice in voice_catalogue().items():
        try:
            language = Language(voice.language)
        except ValueError:
            continue
        if language in REVIEWED:
            found.append(
                Voice(
                    id=f"voice.{name}",
                    language=language,
                    name=name,
                    model=voice.model,
                    speaker=voice.speaker,
                    pace=voice.pace,
                    source=_locate(path, f"{name}:"),
                )
            )
    return found


# --- Voice samples ----------------------------------------------------------------------------


def sample_lines(items: Iterable[Item], language: Language) -> list[tuple[str, str]]:
    """(file stem, text) for the lines a voice says most: openings, greeting, fallback, goodbye."""
    keys = ("opening", "opening_no_name", "inbound_opening", "counsellor_confirms", "farewell")
    by_id = {item.id: item for item in items}
    lines = []
    for number, key in enumerate(keys, 1):
        item = by_id.get(f"{key}.{language.value}")
        if item is not None:
            text = re.sub(r"\{([a-z_]+)\}", lambda m: SAMPLE_VALUES.get(m.group(1), m.group(0)), item.text)
            lines.append((f"{number:02d}-{key}", text))
    return lines


@dataclass
class Samples:
    files: dict[str, list[str]] = field(default_factory=dict)  # file names per voice id
    problems: list[str] = field(default_factory=list)


async def write_voice_samples(
    voices: Iterable[Voice],
    items: list[Item],
    out_dir: Path,
    api_key: str,
    *,
    client: httpx.AsyncClient | None = None,
    url: str = SARVAM_TTS_URL,
) -> Samples:
    """Each voice's sample lines as 8 kHz WAV files. A line Sarvam refuses is skipped and
    reported in `problems`."""
    await asyncio.to_thread(out_dir.mkdir, parents=True, exist_ok=True)
    result = Samples()
    own = client is None
    client = client or httpx.AsyncClient(timeout=60)
    try:
        for voice in voices:
            result.files[voice.id] = []
            for stem, text in sample_lines(items, voice.language):
                where = f"{voice.name} {stem}"
                body = {
                    "text": text,
                    "target_language_code": voice.language.value,
                    "speaker": voice.speaker,
                    "model": voice.model,
                    "pace": voice.pace,
                    "speech_sample_rate": NARROWBAND_HZ,
                }
                try:
                    response = await client.post(url, json=body, headers={"api-subscription-key": api_key})
                except httpx.TransportError as exc:
                    result.problems.append(f"{where}: Sarvam unreachable ({type(exc).__name__})")
                    continue
                if response.status_code >= 400:
                    detail = response.text[:200].replace("\n", " ")
                    result.problems.append(f"{where}: Sarvam refused (HTTP {response.status_code}) {detail}")
                    continue
                try:
                    audio = base64.b64decode((response.json().get("audios") or [""])[0], validate=True)
                except (ValueError, TypeError, AttributeError):
                    audio = b""
                if not audio:
                    result.problems.append(f"{where}: no audio in Sarvam's answer")
                    continue
                path = out_dir / f"{voice.name}-{stem}.wav"
                await asyncio.to_thread(path.write_bytes, audio)
                result.files[voice.id].append(path.name)
    finally:
        if own:
            await client.aclose()
    return result


# --- The workbook -----------------------------------------------------------------------------

READ_ME = [
    ("Native-speaker review: Hindi and Malayalam", True),
    ("", False),
    (
        "Thank you for reviewing. ReachLoop phones parents who enquired about admission, and follows up "
        "on WhatsApp, in English, Hindi and Malayalam. A voice assistant speaks these lines on the phone.",
        False,
    ),
    ("", False),
    ("What to do", True),
    ("1. Open the sheet for your language. Each row is one text.", False),
    ("2. Read 'How it is used' and the English, then the text in column 'Text to review'.", False),
    ("3. In 'Verdict' choose OK, Change or Unsure.", False),
    ("   OK: natural, correct, and polite enough for a parent on the phone.", False),
    (
        "   Change: write the text as you would say it in 'Suggested text'. Keep every {word in braces} "
        "exactly as it is: the system fills it in.",
        False,
    ),
    ("   Unsure: say why in 'Notes'.", False),
    (
        "4. Rows that ask for missing words: write any you would add in 'Suggested text', one per line, "
        "and choose Change. If nothing is missing, choose OK.",
        False,
    ),
    (
        "5. The call openings must still say three things: who is calling and why, that this is an AI "
        "assistant, and that the call is recorded. Please do not drop any of them.",
        False,
    ),
    (
        "6. On the 'Voices' sheet, listen to the sample files for your language. They are recorded at "
        "phone quality (8 kHz). Choose Natural, Acceptable or Not acceptable, and say what sounds wrong.",
        False,
    ),
    ("7. Fill in your name and the date on the 'Sign-off' sheet, and return the file.", False),
    ("", False),
    (
        "Please do not change the ID, Text to review or Source columns: they connect your answers to the "
        "code.",
        False,
    ),
]

HEADERS = [
    "ID",
    "Area",
    "How it is used",
    "English or context",
    "Text to review",
    "Verdict",
    "Suggested text",
    "Notes",
    "Source",
]
WIDTHS = [18, 22, 44, 44, 60, 11, 50, 30, 34]
VOICE_HEADERS = [
    "ID",
    "Voice",
    "Language",
    "Model",
    "Speaker",
    "Pace",
    "Sample files",
    "Verdict",
    "What sounds wrong, or a better voice",
    "Source",
]
VOICE_WIDTHS = [18, 12, 10, 16, 24, 7, 44, 15, 50, 34]
INDIC_FONT = "Nirmala UI"  # Windows' font for Devanagari and Malayalam; other systems substitute


def write_workbook(
    items: list[Item], voices: list[Voice], path: Path, samples: dict[str, list[str]] | None = None
) -> None:
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.worksheet.datavalidation import DataValidation

    wrap = Alignment(wrap_text=True, vertical="top")
    bold = Font(bold=True)
    header_fill = PatternFill("solid", fgColor="DDE7E6")
    locked_fill = PatternFill("solid", fgColor="F3F3F3")
    indic = Font(name=INDIC_FONT, size=12)

    book = Workbook()
    readme = book.active
    readme.title = "Read me"
    readme.column_dimensions["A"].width = 120
    for row, (text, heading) in enumerate(READ_ME, 1):
        cell = readme.cell(row=row, column=1, value=text)
        cell.alignment = wrap
        if heading:
            cell.font = Font(bold=True, size=13 if row == 1 else 11)
    readme.cell(row=len(READ_ME) + 2, column=1, value=f"Pack written {date.today().isoformat()}.")

    def header(sheet: Any, names: list[str], widths: list[int]) -> None:
        for column, (name, width) in enumerate(zip(names, widths, strict=True), 1):
            cell = sheet.cell(row=1, column=column, value=name)
            cell.font, cell.fill = bold, header_fill
            sheet.column_dimensions[cell.column_letter].width = width
        sheet.freeze_panes = "C2"

    for language in REVIEWED:
        sheet = book.create_sheet(SHEET[language])
        header(sheet, HEADERS, WIDTHS)
        rows = [i for i in items if i.language is language]
        verdict = DataValidation(type="list", formula1=f'"{",".join(VERDICTS)}"', allow_blank=True)
        sheet.add_data_validation(verdict)
        for row, item in enumerate(rows, 2):
            values_ = [item.id, item.area, item.usage, item.english, item.text, None, None, None, item.source]
            for column, value in enumerate(values_, 1):
                cell = sheet.cell(row=row, column=column, value=value)
                cell.alignment = wrap
                if column in (1, 5, 9):
                    cell.fill = locked_fill
            sheet.cell(row=row, column=5).font = indic
            sheet.cell(row=row, column=7).font = indic
        if rows:
            verdict.add(f"F2:F{len(rows) + 1}")
        sheet.auto_filter.ref = sheet.dimensions

    voice_sheet = book.create_sheet("Voices")
    header(voice_sheet, VOICE_HEADERS, VOICE_WIDTHS)
    voice_verdict = DataValidation(type="list", formula1=f'"{",".join(VOICE_VERDICTS)}"', allow_blank=True)
    voice_sheet.add_data_validation(voice_verdict)
    for row, voice in enumerate(voices, 2):
        files = "\n".join((samples or {}).get(voice.id, [])) or "(samples not made: ask for them)"
        values_ = [
            voice.id,
            voice.name,
            SHEET[voice.language],
            voice.model,
            voice.speaker,
            voice.pace,
            files,
            None,
            None,
            voice.source,
        ]
        for column, value in enumerate(values_, 1):
            voice_sheet.cell(row=row, column=column, value=value).alignment = wrap
    if voices:
        voice_verdict.add(f"H2:H{len(voices) + 1}")
    voice_sheet.auto_filter.ref = voice_sheet.dimensions

    sign = book.create_sheet("Sign-off")
    for column, (name, width) in enumerate(
        zip(["Language", "Reviewer's name", "Date", "Comments"], [14, 30, 14, 60], strict=True), 1
    ):
        cell = sign.cell(row=1, column=column, value=name)
        cell.font, cell.fill = bold, header_fill
        sign.column_dimensions[cell.column_letter].width = width
    for row, language in enumerate(REVIEWED, 2):
        sign.cell(row=row, column=1, value=SHEET[language])

    path.parent.mkdir(parents=True, exist_ok=True)
    book.save(path)


# --- Checking a returned workbook -------------------------------------------------------------


@dataclass
class Answer:
    text: str
    verdict: str
    suggestion: str
    notes: str


@dataclass
class Findings:
    language: str
    approved: int = 0
    to_apply: list[str] = field(default_factory=list)  # changes asked for and not made yet
    open: list[str] = field(default_factory=list)  # not judged, or unsure
    stale: list[str] = field(default_factory=list)  # the text changed after review
    unreviewed: list[str] = field(default_factory=list)  # texts that are not in the pack
    signed_by: str = ""

    @property
    def done(self) -> bool:
        return bool(self.signed_by) and not (self.to_apply or self.open or self.stale or self.unreviewed)


def _cell(value: Any) -> str:
    return "" if value is None else str(value).strip()


def read_workbook(path: Path) -> tuple[dict[str, Answer], dict[str, Answer], dict[str, str]]:
    """Text answers by id, voice answers by id (text = the voice setting), sign-off by language."""
    from openpyxl import load_workbook

    book = load_workbook(path, read_only=True, data_only=True)
    answers: dict[str, Answer] = {}
    for language in REVIEWED:
        if SHEET[language] not in book.sheetnames:
            continue
        for row in book[SHEET[language]].iter_rows(min_row=2, values_only=True):
            if not row or not _cell(row[0]):
                continue
            answers[_cell(row[0])] = Answer(_cell(row[4]), _cell(row[5]), _cell(row[6]), _cell(row[7]))
    voices: dict[str, Answer] = {}
    if "Voices" in book.sheetnames:
        for row in book["Voices"].iter_rows(min_row=2, values_only=True):
            if not row or not _cell(row[0]):
                continue
            setting = f"{_cell(row[3])} / {_cell(row[4])} / pace {_cell(row[5])}"
            voices[_cell(row[0])] = Answer(setting, _cell(row[7]), _cell(row[8]), "")
    signed: dict[str, str] = {}
    if "Sign-off" in book.sheetnames:
        for row in book["Sign-off"].iter_rows(min_row=2, values_only=True):
            if row and _cell(row[0]):
                signed[_cell(row[0])] = " ".join(filter(None, (_cell(row[1]), _cell(row[2]))))
    book.close()
    return answers, voices, signed


def _wanted_words(suggestion: str) -> list[str]:
    return [w.strip() for w in re.split(r"[\n,;]+", suggestion) if w.strip()]


def check_answers(
    items: list[Item],
    voices: list[Voice],
    answers: dict[str, Answer],
    voice_answers: dict[str, Answer],
    signed: dict[str, str],
) -> list[Findings]:
    words_now: dict[tuple[str, Language], set[str]] = {}
    for item in items:
        if item.group and not item.adds:
            words_now.setdefault((item.group, item.language), set()).add(item.text.casefold())

    results = []
    for language in REVIEWED:
        found = Findings(SHEET[language], signed_by=signed.get(SHEET[language], ""))
        for item in (i for i in items if i.language is language):
            answer = answers.get(item.id)
            label = f"{item.id} ({item.source})"
            if answer is None:
                found.unreviewed.append(f"{label}: {item.text}")
                continue
            verdict = answer.verdict.casefold()
            if item.adds:
                wanted = _wanted_words(answer.suggestion) if verdict == "change" else []
                have = words_now.get((item.group, language), set())
                missing = [w for w in wanted if w.casefold() not in have]
                if verdict == "ok" or (verdict == "change" and not missing):
                    found.approved += 1
                elif verdict == "change":
                    found.to_apply.append(f"{label}: add {', '.join(missing)}")
                else:
                    found.open.append(f"{label}: {answer.verdict or 'no verdict'} {answer.notes}".rstrip())
                continue
            if not _same(answer.text, item.text):
                if verdict == "change" and _same(answer.suggestion, item.text):
                    found.approved += 1  # the reviewer's wording is now in the code
                else:
                    found.stale.append(f"{label}: reviewed {answer.text!r}, now {item.text!r}")
            elif verdict == "ok":
                found.approved += 1
            elif verdict == "change":
                found.to_apply.append(f"{label}: {item.text!r} -> {answer.suggestion!r}")
            else:
                found.open.append(f"{label}: {answer.verdict or 'no verdict'} {answer.notes}".rstrip())

        for voice in (v for v in voices if v.language is language):
            answer = voice_answers.get(voice.id)
            label = f"{voice.id} ({voice.source})"
            if answer is None:
                found.unreviewed.append(f"{label}: {voice.setting}")
            elif not _same(answer.text, voice.setting):
                found.stale.append(f"{label}: heard {answer.text!r}, now {voice.setting!r}")
            elif answer.verdict in ("Natural", "Acceptable"):
                found.approved += 1
            elif answer.verdict == "Not acceptable":
                found.to_apply.append(f"{label}: voice not acceptable: {answer.suggestion}")
            else:
                found.open.append(f"{label}: not listened to yet")
        results.append(found)
    return results


def report(findings: list[Findings]) -> str:
    lines = []
    for found in findings:
        state = "DONE" if found.done else "OPEN"
        signer = found.signed_by or "nobody"
        lines.append(f"{found.language}: {state}, {found.approved} approved, signed by {signer}")
        for title, rows in (
            ("Changes to make", found.to_apply),
            ("Not judged yet, or unsure", found.open),
            ("Changed after review: review again", found.stale),
            ("Not in this pack: export a new one", found.unreviewed),
        ):
            if rows:
                lines.append(f"  {title} ({len(rows)}):")
                lines.extend(f"    - {row}" for row in rows)
        lines.append("")
    return "\n".join(lines).rstrip()
