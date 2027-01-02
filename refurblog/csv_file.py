"""Turns uploaded CSV files into lines, and settles what their numbers and dates mean.

Nothing is guessed. What can mean two things becomes a question, and what has no meaning stays as it was typed,
so that the forms can say what is wrong with it.
"""

import csv
import re
import zlib
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, field
from datetime import date
from io import BytesIO, StringIO
from typing import BinaryIO
from zipfile import ZIP_DEFLATED, ZIP_STORED, BadZipFile, ZipFile

from refurblog.csv_tables import MOST_BYTES, MOST_LINES, TABLES, Column, plain_text
from refurblog.device_text import day_text
from refurblog.money import read_money

NO_FILE = "Choose a file first."
NO_LINES = "There are no lines in this file."
TOO_LARGE = "These files are too large. The limit is 5 MB together."
TOO_MANY_LINES = "These files have too many lines. The limit is 20,000 together."
SPREADSHEET = 'This is a spreadsheet file. Save it as "CSV UTF-8" first, then choose that file.'
NOT_READABLE = "RefurbLog cannot read this file. Use a CSV file, or the ZIP of an export."
NOT_UTF8 = 'The letters in this file cannot be read safely. Save it as "CSV UTF-8" and choose it again.'
UNKNOWN_COLUMNS = "RefurbLog does not know these columns. Compare them with the empty template."

SPLIT = "may have an amount that is split in two. Write 12.50 with a point, and 12 as 12.00."
IS_SPLIT = "This amount is split in two. Write 12.50 with a point, and 12 as 12.00."
TWO_DECIMALS = "Use at most 2 decimals."
FOUR_DIGITS = "Write the year with 4 digits."
BOTH_ORDERS = (
    "Some dates in this file have the day first, and some have the month first. Write this one like 2026-12-24."
)

# A note has at most 5,000 letters, so no real line comes near this. A longer one would fill the memory with cells.
LONGEST_LINE = 100_000

# Python unpacks the other kinds without a limit, so a small file could fill the memory.
_USUAL_PACKING = ZIP_STORED, ZIP_DEFLATED
_ZIP = b"PK\x03\x04", b"PK\x05\x06"
_OLD_EXCEL = b"\xd0\xcf\x11\xe0"
_UTF16 = b"\xff\xfe", b"\xfe\xff"
# Most of these have a zero byte too, but not always.
_OTHER_KINDS = b"%PDF", b"\xff\xd8\xff", b"\x89PNG", b"GIF8", b"RIFF"
_PLAIN_NAME = re.compile(r"[^/\\]+\.csv", re.IGNORECASE)

# 3.5E+14, 3.5E14 and 356938035643809.0. A whole number with an E, such as 12E5, can be a real serial number.
_DAMAGED = re.compile(r"[0-9]+(?:[.,][0-9]+)?[eE]\+[0-9]+|[0-9]+[.,][0-9]+[eE][0-9]+|[0-9]+[.,]0+")

_YEAR_FIRST = re.compile(r"([1-9][0-9]{3})-([0-9]{1,2})-([0-9]{1,2})")
_WITH_DOTS = re.compile(r"([0-9]{1,2})\.([0-9]{1,2})\.([1-9][0-9]{3})")
_DAY_OR_MONTH_FIRST = re.compile(r"([0-9]{1,2})([/-])([0-9]{1,2})\2([1-9][0-9]{3})")
_SHORT_YEAR = re.compile(r"[0-9]{1,2}([./-])[0-9]{1,2}\1[0-9]{2}")

# 1.200 can be one thousand two hundred, or one and 20 cents.
_UNCLEAR = re.compile(r"[1-9][0-9]{0,2}([.,])[0-9]{3}")
_DECIMALS = re.compile(r"([0-9]+)([.,])([0-9]+)")
_CENTS = re.compile(r".*([.,])[0-9]{1,2}")
# 12,50 and 1,234.50 and 1.200,50 without quotes are two cells, and so is a rate such as 61,4950. For each kind, this
# is what can stand before the comma and what after it.
_SPLIT = {
    "amount": (
        re.compile(r"[0-9]+|[1-9][0-9]{0,2}(?:[. \u00a0\u202f][0-9]{3})+"),
        re.compile(r"[0-9]{1,3}|[0-9]{3}\.[0-9]{1,2}"),
    ),
    "rate": (re.compile("[0-9]+"), re.compile("[0-9]{1,6}")),
}
_SIGNS = {".": "dot", ",": "comma"}


class FileProblem(Exception):
    """Nothing in the upload can be used. The text is for the page."""

    def __init__(self, text: str):
        super().__init__(text)
        self.text = text


@dataclass(frozen=True)
class CsvLine:
    """One line of a file, with its number in a spreadsheet and a cell for every column that an import uses."""

    line: int
    cells: dict[str, str]


@dataclass(frozen=True)
class Mistake:
    table: str
    line: int
    column: str
    text: str


@dataclass(frozen=True)
class Pair:
    """Two cells next to each other that can be one amount, such as 12 and 50."""

    line: int
    column: str
    cell: str
    next_column: str
    next_cell: str


@dataclass(frozen=True)
class Upload:
    """The lines of every file, by its table. `unknown` has the names of the columns that are not used.

    `pairs` has what can be an amount that was split in two, by its table. Only settle needs it.
    """

    tables: dict[str, list[CsvLine]]
    unknown: list[str]
    mistakes: list[Mistake]
    pairs: dict[str, list[Pair]] = field(default_factory=dict)


@dataclass(frozen=True)
class Question:
    """Something in a file that can mean two things. The answers have a code, and the text to show."""

    name: str
    text: str
    answers: dict[str, str]


class _Wrong(ValueError):
    """A cell with a mistake that the forms would not see."""


def read_upload(files: list[BinaryIO]) -> Upload:
    """Every line of these CSV files, or of a ZIP with them. Everything stays in memory."""
    if not files:
        raise FileProblem(NO_FILE)
    contents = _unpacked(_contents(files))
    upload = Upload({}, [], [])
    for content in contents:
        _add_file(upload, _text(content), is_alone=len(contents) == 1)
    if not any(upload.tables.values()):
        raise FileProblem(NO_LINES)
    return upload


def settle(upload: Upload, answers: Mapping[str, str]) -> tuple[Upload, list[Question], list[str]]:
    """The upload with every date as 2026-04-03 and every amount as 1200.50.

    Also the questions that are still open, and a sentence for each file on how its dates were read. While a
    question is open, its cells stay as they were typed. The upload that came in does not change.
    """
    tables, mistakes, questions, notes = {}, list(upload.mistakes), [], []
    for table, lines in upload.tables.items():
        mistakes.extend(_split_mistakes(table, upload.pairs.get(table, []), answers, questions))
        days, amounts = _names(table, "day"), _names(table, "amount")
        read_day = _day_reader(table, _cells(lines, days), answers, questions, notes)
        read_amount = _amount_reader(table, _cells(lines, amounts), answers, questions)
        readers = dict.fromkeys(days, read_day) | dict.fromkeys(amounts, read_amount)
        tables[table] = [_settled(table, line, readers, mistakes) for line in lines]
    return Upload(tables, upload.unknown, mistakes, upload.pairs), questions, notes


# Files


def _contents(files: list[BinaryIO]) -> list[bytes]:
    contents, left = [], MOST_BYTES
    for file in files:
        contents.append(_read_most(file, left))
        left -= len(contents[-1])
    return contents


def _read_most(file: BinaryIO, left: int) -> bytes:
    """The whole file, without ever reading much more than what is allowed."""
    content = file.read(left + 1)
    if len(content) > left:
        raise FileProblem(TOO_LARGE)
    return content


def _unpacked(contents: list[bytes]) -> list[bytes]:
    """The same files, with those inside a ZIP in its place."""
    files, left = [], MOST_BYTES
    for content in contents:
        for file in _zip_files(content, left) if content.startswith(_ZIP) else [content]:
            files.append(file)
            left -= len(file)
            if left < 0:
                raise FileProblem(TOO_LARGE)
    if not files:
        raise FileProblem(NO_LINES)
    return files


def _zip_files(content: bytes, left: int) -> Iterator[bytes]:
    """The CSV files in a ZIP. The size that a ZIP says it has can be wrong, so only what comes out counts."""
    try:
        with ZipFile(BytesIO(content)) as zipped:
            names = zipped.namelist()
            # Python warns about a file that is there twice, and its name would end up in the log.
            if len({member.header_offset for member in zipped.infolist()}) < len(names):
                raise FileProblem(NOT_READABLE)
            if _is_spreadsheet(zipped, names):
                raise FileProblem(SPREADSHEET)
            for member in zipped.infolist():
                if member.compress_type not in _USUAL_PACKING or not _PLAIN_NAME.fullmatch(member.filename):
                    raise FileProblem(NOT_READABLE)
                with zipped.open(member) as file:
                    unpacked = _read_most(file, left)
                left -= len(unpacked)
                yield unpacked
    # A locked ZIP is a RuntimeError, and a damaged one can be any of these.
    except (BadZipFile, RuntimeError, zlib.error, EOFError, OSError, ValueError) as error:
        raise FileProblem(NOT_READABLE) from error


def _is_spreadsheet(zipped: ZipFile, names: list[str]) -> bool:
    """If this is a file of Excel or LibreOffice, which are ZIPs too."""
    if any(name.startswith("xl/") for name in names):
        return True
    if "mimetype" not in names or zipped.getinfo("mimetype").compress_type not in _USUAL_PACKING:
        return False
    with zipped.open("mimetype") as file:
        return file.read(100).startswith(b"application/vnd.oasis.opendocument.spreadsheet")


def _text(content: bytes) -> str:
    if content.startswith(_OLD_EXCEL):
        raise FileProblem(SPREADSHEET)
    if content.startswith(_UTF16):
        raise FileProblem(NOT_UTF8)
    if b"\0" in content or content.startswith(_OTHER_KINDS):
        raise FileProblem(NOT_READABLE)
    try:
        return content.decode("utf-8-sig")
    except UnicodeDecodeError as error:
        raise FileProblem(NOT_UTF8) from error


# Lines


def _add_file(upload: Upload, text: str, is_alone: bool) -> None:
    """Add the lines of one file to the upload."""
    if not text.strip():
        raise FileProblem(NO_LINES)
    sign, header, table = _header(text)
    if table in upload.tables:
        raise FileProblem(f"{table}.csv is there twice.")
    # With more than one file, a line number alone does not say where to look.
    place = "" if is_alone else f"{table}.csv: "
    places = _places(table, header, place, upload.unknown)
    left = MOST_LINES - sum(map(len, upload.tables.values()))
    lines = upload.tables[table] = []
    empty = {column.name: "" for column in TABLES[table] if not column.ignored}
    # A spreadsheet adds columns without a name at the end. Nothing may be in them.
    width = max(index for index, name in enumerate(header, 1) if name)
    for number, row in _rows(text, sign, place):
        if not any(cell.strip() for cell in row):
            continue
        # Also an empty cell too many: 12,50 without quotes is two cells, and everything after it moves.
        if len(row) > len(header) or any(cell.strip() for cell in row[width:]):
            raise _broken(number, place)
        has_room = len(row) < len(header) or width < len(header)
        for index in _split_amounts(places, row) if sign == "," else ():
            following = places[index + 1]
            if has_room or (following and following.kind in ("text", "amount")):
                raise FileProblem(f"{place}Line {number} {SPLIT}")
            # No form would refuse a short number in these columns, so only a question can settle it.
            if not following or following.kind in ("rate", "whole", "serial", "ref"):
                name = following.name if following else header[index + 1] or "(no name)"
                pair = Pair(number, places[index].name, row[index].strip(), name, row[index + 1].strip())
                upload.pairs.setdefault(table, []).append(pair)
        if len(lines) == left:
            raise FileProblem(TOO_MANY_LINES)
        line = CsvLine(number, empty.copy())
        for column, cell in zip(places, row):
            if column:
                line.cells[column.name] = _cell(column, cell)
                if column.kind == "serial" and _DAMAGED.fullmatch(cell.strip()):
                    upload.mistakes.append(Mistake(table, number, column.name, _damaged_text(cell.strip())))
        lines.append(line)


def _header(text: str) -> tuple[str, list[str], str]:
    """The separator, the names in the first line, and the table of this file. It is what gives the most columns."""
    best, is_broken = None, False
    for sign in (",", ";"):
        try:
            row = next(_reader(text, sign), [])
        except csv.Error:
            is_broken = True
            continue
        header = [" ".join(name.split()) for name in row]
        for table in TABLES:
            fit = _fit(table, header)
            if best is None or fit > best[0]:
                best = fit, sign, header, table
    # One known name, such as "Name", says nothing. Every file needs more than that.
    if best and best[0][0] >= 2:
        return best[1:]
    raise _broken(1, "") if is_broken else FileProblem(UNKNOWN_COLUMNS)


def _fit(table: str, header: list[str]) -> tuple[int, int]:
    """How many columns of this table are there, and how few needed ones are missing."""
    names = {name.casefold() for name in header}
    missing = [column for column in TABLES[table] if column.needed and column.name.casefold() not in names]
    return sum(column.name.casefold() in names for column in TABLES[table]), -len(missing)


def _places(table: str, header: list[str], place: str, unknown: list[str]) -> list[Column | None]:
    """The column at each place of a line, or None for one that is not used."""
    columns = {column.name.casefold(): column for column in TABLES[table]}
    found = [columns.get(name.casefold()) for name in header]
    for column in TABLES[table]:
        if found.count(column) > 1:
            raise FileProblem(f'{place}The column "{column.name}" is there twice.')
        if column.needed and column not in found:
            raise FileProblem(f'{table}.csv has no column "{column.name}".')
    names = [name for name, column in zip(header, found) if name and not column]
    unknown[:] = dict.fromkeys(unknown + names)
    return [column if column and not column.ignored else None for column in found]


def _rows(text: str, sign: str, place: str) -> Iterator[tuple[int, list[str]]]:
    """Every line after the names, with its number. A cell with line breaks is still one line, as in a spreadsheet."""
    reader = _reader(text, sign)
    next(reader)
    number = 1
    while True:
        number += 1
        try:
            row = next(reader)
        except StopIteration:
            return
        except csv.Error as error:
            raise _broken(number, place) from error
        yield number, row


def _reader(text: str, sign: str) -> Iterator[list[str]]:
    """What csv reads, but a line that is too long is an error. Line breaks inside a cell do not make it shorter."""
    length = 0

    def pieces() -> Iterator[str]:
        nonlocal length
        for piece in StringIO(text, newline=""):
            length += len(piece)
            if length > LONGEST_LINE:
                raise csv.Error("The line is too long")
            yield piece

    for row in csv.reader(pieces(), delimiter=sign, strict=True):
        length = 0
        yield row


def _split_amounts(places: list[Column | None], row: list[str]) -> Iterator[int]:
    """The places of amounts that a decimal comma without quotes could have split into two cells.

    The number of cells does not always show it, because the last cell of a line can be left out. So this also finds
    good cells, such as a price of 12 next to a battery health of 50. But a wrong price is worse.
    """
    for index, column in enumerate(places[: len(row) - 1]):
        if not column or column.kind not in _SPLIT:
            continue
        before, after = _SPLIT[column.kind]
        is_split = before.fullmatch(row[index].strip()) and after.fullmatch(row[index + 1].strip())
        if is_split and not _is_whole_amount(places[index + 1 :], row[index + 1 :]):
            yield index


def _is_whole_amount(places: list[Column | None], row: list[str]) -> bool:
    """If these cells start with an amount and its currency. After a split, the currency is one cell further."""
    kinds = [column.kind if column else "" for column in places[:2]]
    return kinds == ["amount", "pick"] and len(row) > 1 and row[1].strip().isalpha()


def _broken(number: int, place: str) -> FileProblem:
    return FileProblem(f"{place}Line {number} cannot be read. Check its quotes and its number of columns.")


def _cell(column: Column, cell: str) -> str:
    return plain_text(cell) if column.kind in ("text", "serial") else plain_text(cell.strip())


def _damaged_text(cell: str) -> str:
    return f"A spreadsheet damaged this number: {cell}. Type it again in a column with text format."


# What numbers and dates mean


def _names(table: str, kind: str) -> list[str]:
    return [column.name for column in TABLES[table] if column.kind == kind and not column.ignored]


def _cells(lines: list[CsvLine], names: list[str]) -> list[str]:
    return [cell for line in lines for name in names if (cell := line.cells[name])]


def _settled(table: str, line: CsvLine, readers: dict[str, Callable[[str], str]], mistakes: list[Mistake]) -> CsvLine:
    """The same line with its dates and amounts settled. A cell with a mistake stays as it was typed."""
    cells = line.cells.copy()
    for name, read in readers.items():
        try:
            cells[name] = read(cells[name])
        except _Wrong as wrong:
            mistakes.append(Mistake(table, line.line, name, str(wrong)))
    return CsvLine(line.line, cells)


def _answer(question: Question, answers: Mapping[str, str], questions: list[Question]) -> str | None:
    """The answer to this question. Without a real one, it goes to the open questions."""
    answer = answers.get(question.name)
    if answer in question.answers:
        return answer
    questions.append(question)
    return None


def _split_mistakes(
    table: str, pairs: list[Pair], answers: Mapping[str, str], questions: list[Question]
) -> list[Mistake]:
    """Asks if 12,50 is one amount or the cells of two columns. One amount is a mistake in each of these lines.

    Every column with such amounts has a question of its own, because the answer can be different.
    """
    mistakes = []
    for column in dict.fromkeys(pair.column for pair in pairs):
        same = [pair for pair in pairs if pair.column == column]
        first = same[0]
        both = f"{first.cell},{first.next_cell}"
        text = f"What does {both} mean in line {first.line} of {table}.csv?"
        meanings = {"two": f"{column} {first.cell}, {first.next_column} {first.next_cell}", "one": f"{column} {both}"}
        if _answer(Question(f"{table}-split-{column}", text, meanings), answers, questions) == "one":
            mistakes.extend(Mistake(table, pair.line, column, IS_SPLIT) for pair in same)
    return mistakes


def _day_reader(
    table: str, cells: list[str], answers: Mapping[str, str], questions: list[Question], notes: list[str]
) -> Callable[[str], str]:
    """Finds out if 03/04/2026 has the day or the month first in this file, and returns what reads its dates."""
    found = {cell: numbers for cell in cells if (numbers := _day_and_month(cell))}
    orders = {"day" if first > 12 else "month" for first, second, _ in found.values() if max(first, second) > 12}
    is_mixed = len(orders) == 2
    order = None if is_mixed else next(iter(orders), None)
    # 04/04/2026 is the same date in both orders.
    unclear = next((cell for cell, (first, second, _) in found.items() if first != second), None)
    if not is_mixed and not order and unclear:
        meanings = {order: day_text(_date(found[unclear], order)) for order in ("day", "month")}
        question = Question(f"{table}-day", f"What does {unclear} mean in {table}.csv?", meanings)
        order = _answer(question, answers, questions)
    if order:
        notes.extend(_order_note(table, found, order))

    def read(cell: str) -> str:
        if match := _YEAR_FIRST.fullmatch(cell):
            year, month, day = match.groups()
        elif match := _WITH_DOTS.fullmatch(cell):
            day, month, year = match.groups()
        elif _SHORT_YEAR.fullmatch(cell):
            raise _Wrong(FOUR_DIGITS)
        elif numbers := found.get(cell):
            if is_mixed:
                raise _Wrong(BOTH_ORDERS)
            first, second, year = numbers
            if not order and first != second:
                return cell
            day, month = (second, first) if order == "month" else (first, second)
        else:
            return cell
        return f"{year}-{int(month):02}-{int(day):02}"

    return read


def _day_and_month(cell: str) -> tuple[int, int, int] | None:
    """The numbers of a date such as 24/12/2026. None if it cannot be a date in any order."""
    match = _DAY_OR_MONTH_FIRST.fullmatch(cell)
    if not match:
        return None
    first, second, year = int(match[1]), int(match[3]), int(match[4])
    return (first, second, year) if min(first, second) in range(1, 13) else None


def _date(numbers: tuple[int, int, int], order: str) -> date:
    first, second, year = numbers
    return date(year, second, first) if order == "day" else date(year, first, second)


def _order_note(table: str, found: dict[str, tuple[int, int, int]], order: str) -> list[str]:
    """One sentence with the first date that shows the order. 30/02/2026 is no date, so it shows nothing."""
    for cell, numbers in found.items():
        try:
            day = _date(numbers, order)
        except ValueError:
            continue
        if numbers[0] != numbers[1]:
            return [f"Dates in {table}.csv have the {order} first: {cell} is {day_text(day)}."]
    return []


def _amount_reader(
    table: str, cells: list[str], answers: Mapping[str, str], questions: list[Question]
) -> Callable[[str], str]:
    """Finds out what 1.200 and 1,200 mean in this file, and returns what reads its amounts."""
    decimal_signs = {_decimal_sign(cell) for cell in cells}
    meanings = {}
    for sign, other in ((".", ","), (",", ".")):
        unclear = next((cell for cell in cells if (match := _UNCLEAR.fullmatch(cell)) and match[1] == sign), None)
        if not unclear:
            continue
        if other in decimal_signs and sign not in decimal_signs:
            meanings[sign] = "thousands"
            continue
        whole, part = unclear.split(sign)
        both = {"thousands": whole + part, "decimals": f"{whole}.{part[:2]}{part[2:].rstrip('0')}"}
        question = Question(f"{table}-{_SIGNS[sign]}", f"What does {unclear} mean in {table}.csv?", both)
        meanings[sign] = _answer(question, answers, questions)

    def read(cell: str) -> str:
        meaning = meanings[match[1]] if (match := _UNCLEAR.fullmatch(cell)) else "clear"
        if not meaning:
            return cell
        text = cell if meaning == "thousands" else _short_decimals(cell)
        try:
            # It reads 1.200 as thousands, as in the forms.
            whole, cents = divmod(read_money(text), 100)
        except ValueError:
            return cell
        return f"{whole}.{cents:02}"

    return read


def _decimal_sign(cell: str) -> str | None:
    """The sign that clearly starts the decimals of this amount."""
    if _UNCLEAR.fullmatch(cell):
        return None
    if match := _DECIMALS.fullmatch(cell):
        return match[2]
    try:
        read_money(cell)
    except ValueError:
        return None
    match = _CENTS.fullmatch(cell)
    return match[1] if match else None


def _short_decimals(cell: str) -> str:
    """12.500 as 12.50. More than two real decimals are a mistake, because nobody can pay them."""
    match = _DECIMALS.fullmatch(cell)
    if not match or len(match[3]) <= 2:
        return cell
    whole, _, part = match.groups()
    if part[2:].strip("0"):
        raise _Wrong(TWO_DECIMALS)
    return f"{whole}.{part[:2]}"
