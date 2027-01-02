import csv
import os
import random
import time
import tracemalloc
from io import BytesIO, StringIO
from zipfile import ZIP_BZIP2, ZIP_DEFLATED, ZipFile

import pytest

from refurblog.csv_export import device_template, tables_of, write_export, write_templates
from refurblog.csv_file import CsvLine, FileProblem, Mistake, Question, read_upload, settle
from refurblog.csv_tables import MOST_BYTES, MOST_LINES, TABLES
from refurblog.database import get_db

DEVICE = {"Type": "Laptop", "Model": "Aspire 3", "Status": "Arrived"}
COST = {"Kind": "Customs", "Amount": "5.00", "Currency": "EUR", "Date": "2026-12-24"}

NOT_READABLE = "RefurbLog cannot read this file. Use a CSV file, or the ZIP of an export."
NO_LINES = "There are no lines in this file."
SPREADSHEET = 'This is a spreadsheet file. Save it as "CSV UTF-8" first, then choose that file.'
LETTERS = 'The letters in this file cannot be read safely. Save it as "CSV UTF-8" and choose it again.'
TOO_LARGE = "These files are too large. The limit is 5 MB together."
TOO_MANY = "These files have too many lines. The limit is 20,000 together."
UNKNOWN = "RefurbLog does not know these columns. Compare them with the empty template."

SPLIT = "Line 2 may have an amount that is split in two. Write 12.50 with a point, and 12 as 12.00."

TWO_DECIMALS = "Use at most 2 decimals."
FOUR_DIGITS = "Write the year with 4 digits."
BOTH_ORDERS = (
    "Some dates in this file have the day first, and some have the month first. Write this one like 2026-12-24."
)


def csv_of(rows, sign=",", end="\r\n"):
    """A file with these rows, the names of the columns first."""
    text = StringIO(newline="")
    csv.writer(text, delimiter=sign, lineterminator=end).writerows(rows)
    return text.getvalue().encode()


def file_of(*lines, needed=DEVICE, sign=","):
    """A file with one line for each of these, and the needed columns filled in."""
    lines = [needed | line for line in lines]
    names = list(dict.fromkeys(name for line in lines for name in line))
    return csv_of([names, *([line.get(name, "") for name in names] for line in lines)], sign)


def zip_of(files, kind=ZIP_DEFLATED):
    target = BytesIO()
    with ZipFile(target, "w", kind) as zipped:
        for name, content in files.items():
            zipped.writestr(name, content)
    return target.getvalue()


def read(*contents):
    return read_upload([BytesIO(content) for content in contents])


def problem(*contents):
    with pytest.raises(FileProblem) as caught:
        read(*contents)
    return caught.value.text


def filled(line):
    """The cells of a line that are not empty."""
    return {name: cell for name, cell in line.cells.items() if cell}


def column_of(name, cells, answers):
    """Every cell of this column after settle, or the text of its mistake."""
    upload, questions, _ = settle(read(file_of(*({name: cell} for cell in cells))), answers)
    texts = {mistake.line: mistake.text for mistake in upload.mistakes}
    assert {(mistake.table, mistake.column) for mistake in upload.mistakes} <= {("devices", name)}
    return [texts.get(line.line, line.cells[name]) for line in upload.tables["devices"]], questions


# Files


@pytest.mark.parametrize("mark", [b"", b"\xef\xbb\xbf"])
@pytest.mark.parametrize("end", ["\n", "\r\n"])
@pytest.mark.parametrize("sign", [",", ";"])
def test_both_kinds_of_files(sign, end, mark):
    note = 'Тастатура, "loose"; still works\nSecond line'
    rows = [["Type", "Model", "Status", "Note"], ["Laptop", 'Dell 14"', "Arrived", note]]
    upload = read(mark + csv_of(rows, sign, end))
    [line] = upload.tables["devices"]
    assert filled(line) == {"Type": "Laptop", "Model": 'Dell 14"', "Status": "Arrived", "Note": note}
    assert (line.line, upload.unknown, upload.mistakes) == (2, [], [])


@pytest.mark.parametrize("table", TABLES)
def test_file_is_known_by_its_columns(table):
    names = [column.name for column in TABLES[table]]
    random.Random(3).shuffle(names)
    upload = read(csv_of([[f" {name.upper()} " for name in names], [f"x{name}" for name in names]]))
    used = [column.name for column in TABLES[table] if not column.ignored]
    assert upload.tables == {table: [CsvLine(2, {name: f"x{name}" for name in used})]}
    assert upload.unknown == []


@pytest.mark.parametrize("table", TABLES)
def test_file_is_known_by_its_needed_columns(table):
    names = [column.name for column in TABLES[table] if column.needed]
    upload = read(csv_of([names, ["x"] * len(names)]))
    assert list(upload.tables) == [table]
    # A column that is not in the file is the same as an empty one.
    assert list(upload.tables[table][0].cells) == [column.name for column in TABLES[table] if not column.ignored]


def test_saved_again_by_a_spreadsheet():
    first = file_of(
        {"Got on": "2026-12-24", "Price": "12.50", "Currency": "EUR", "Rate": "61.5", "Note": "Кирилица"},
        {"Got on": "2026-12-03", "Price": "1200.00", "Currency": "EUR", "Rate": "1", "Note": ""},
    )
    names = ["Note", "Rate", "Price", "Model", "Currency", "Status", "Type", "Got on"]
    again = csv_of(
        [
            names,
            ["Кирилица", "61,5", "12,5", "Aspire 3", "EUR", "Arrived", "Laptop", "24.12.2026"],
            ["", "1", "1200", "Aspire 3", "EUR", "Arrived", "Laptop", "03.12.2026"],
            *[[""] * len(names)] * 3,
        ],
        ";",
    )
    before, after = (settle(read(content), {}) for content in (first, again))
    assert before[1:] == after[1:] == ([], [])
    assert before[0].mistakes == after[0].mistakes == []
    # A rate is only read by the form, which takes both signs.
    for upload in (before[0], after[0]):
        for line in upload.tables["devices"]:
            line.cells["Rate"] = line.cells["Rate"].replace(",", ".")
    assert before[0].tables == after[0].tables
    assert [line.cells["Price"] for line in after[0].tables["devices"]] == ["12.50", "1200.00"]


@pytest.mark.parametrize("comma", [False, True])
def test_every_line_of_an_export(full, comma):
    target = BytesIO()
    with full.app_context():
        tables = tables_of(get_db(), "EUR")
    write_export(tables, target, comma)
    upload, questions, notes = settle(read(target.getvalue()), {})
    assert (questions, notes, upload.unknown, upload.mistakes) == ([], [], [], [])
    assert list(upload.tables) == list(TABLES)
    for table, lines in tables.items():
        assert lines, table
        rates = [column.name for column in TABLES[table] if column.kind == "rate"]
        used = [column.name for column in TABLES[table] if not column.ignored]
        for line in upload.tables[table]:
            line.cells.update({name: line.cells[name].replace(",", ".") for name in rates})
        assert [line.cells for line in upload.tables[table]] == [
            {name: line[name] for name in used} for line in lines
        ]


def test_texts_come_back_from_an_export():
    # These get a ' in an export, or start with one of their own.
    cells = ["=1+1", "'=1+1", "-5", "@home", "00123", "12E5", "'quoted'", "356938035643809.0", "  two  spaces "]
    cells += ["3.5E+14", "1.5E10", "3,5e14", "1E+14", "'1.5E10", "5CD12E+5"]
    empty = {column.name: "" for column in TABLES["devices"]}
    lines = [empty | DEVICE | {"Serial number or IMEI": cell, "Note": cell} for cell in cells]
    target = BytesIO()
    write_export({"devices": lines}, target, comma=False)
    upload = read(target.getvalue())
    assert upload.mistakes == []
    found = [(line.cells["Serial number or IMEI"], line.cells["Note"]) for line in upload.tables["devices"]]
    assert found == [(cell, cell) for cell in cells]


def test_lines_are_counted_like_in_a_spreadsheet():
    text = 'Type,Model,Status,Note\r\nLaptop,A,Arrived,"1\n2\r\n3"\r\n\r\n,,,\r\nLaptop,B,Arrived,\r\n'
    upload = read(text.encode())
    assert [(line.line, line.cells["Model"]) for line in upload.tables["devices"]] == [(2, "A"), (5, "B")]


def test_short_line_has_empty_cells():
    upload = read(b"Type,Model,Status,Note,Brand\nLaptop,A,Arrived\n")
    assert filled(upload.tables["devices"][0]) == {"Type": "Laptop", "Model": "A", "Status": "Arrived"}


def test_unknown_columns_are_named():
    upload = read(
        file_of({"Colour": "Red", "My shelf": "3", "Cost": "999999", "Profit": "x"}),
        file_of({"Colour": "Blue", "Shop": "Ebay"}, needed=COST),
    )
    assert upload.unknown == ["Colour", "My shelf", "Shop"]
    assert filled(upload.tables["devices"][0]) == DEVICE
    assert filled(upload.tables["costs"][0]) == COST


WIDE = {
    "empty names": (b"Type,Model,Status" + b"," * 4_900_000 + b"\nLaptop,A,Arrived\n", 1),
    "one name": (b"Type,Model,Status" + b",ab" * 1_600_000 + b"\nLaptop,A,Arrived\n", 1),
    "other names": (csv_of([[*DEVICE, *(f"{number:x}" for number in range(800_000))], ["x"] * 3]), 1),
    "names with line breaks": (b"Type,Model,Status" + b',"ab\n"' * 800_000, 1),
    "line with line breaks": (b"Type,Model,Status\nLaptop,A,Arrived" + b',"ab\n"' * 800_000, 2),
    "line": (b"Type,Model,Status\nLaptop,A,Arrived\n" + b"ab," * 1_600_000, 3),
}


@pytest.mark.parametrize(("content", "line"), WIDE.values(), ids=WIDE)
def test_very_wide_lines(content, line):
    # Nobody else can use the app while this runs, and a list of a million cells needs a lot of memory.
    tracemalloc.start()
    start = time.perf_counter()
    try:
        assert problem(content) == f"Line {line} cannot be read. Check its quotes and its number of columns."
        assert time.perf_counter() - start < 2
        assert tracemalloc.get_traced_memory()[1] < 40_000_000
    finally:
        tracemalloc.stop()


def test_longest_line_of_an_export():
    line = {column.name: "Ж" * 200 for column in TABLES["devices"]} | {"Note": 'Ж"\n' * 1666, "Price": "", "Rate": ""}
    target = BytesIO()
    write_export({"devices": [line]}, target, comma=False)
    assert read(target.getvalue()).tables["devices"][0].cells["Note"] == line["Note"]


def test_columns_without_a_name():
    # A spreadsheet can add empty columns at the end. A value in one of them belongs nowhere.
    assert read(b"Type,Model,Status,,\nLaptop,A,Arrived,,\n").unknown == []
    assert problem(b"Type,Model,Status,,\nLaptop,A,Arrived,,x\n").startswith("Line 2 cannot be read.")


def test_amount_that_is_split_over_two_columns():
    # A decimal comma without quotes moves everything after it. The last cell is empty, but it is one too many.
    text = problem(b"Type,Model,Status,Price,Battery health,Note\nLaptop,A,Arrived,12,50,,\n")
    assert text == "Line 2 cannot be read. Check its quotes and its number of columns."


@pytest.mark.parametrize(
    "text",
    [
        "Type,Model,Status,Price,Note\nLaptop,A,Arrived,12,50\n",
        "Type,Model,Status,Price,Note,\nLaptop,A,Arrived,12,50,\n",
        "Type,Model,Status,Price,Battery health,Note\nLaptop,A,Arrived,12,5\n",
        "Type,Model,Status,Price,Drive GB,Note\nLaptop,A,Arrived,1,200\n",
        "Type,Model,Status,Price,Colour,Note\nLaptop,A,Arrived,12,50\n",
        "Type,Model,Status,Rate,Note,Brand\nLaptop,A,Arrived,61,4950\n",
        "Type,Model,Status,Price,Note\nLaptop,A,Arrived,1,234.50\n",
        "Type,Model,Status,Price,Note\nLaptop,A,Arrived,1 200,50\n",
        "Type,Model,Status,Price,Note\nLaptop,A,Arrived,1.200,50\n",
        "Type,Model,Status,Expected rate,Sold for,Sold currency,Note\nLaptop,A,Sold,61,5,120,EUR\n",
        "Type,Model,Status,Expected rate,Sold for,Sold currency,Note\nLaptop,A,Arrived,61,5,,\n",
    ],
)
def test_amount_that_is_split_in_a_short_line(text):
    # The line has room for one more cell, so the number of columns does not show it.
    assert problem(text.encode()) == SPLIT


@pytest.mark.parametrize("change", ["nothing", "empty column", "last cells left out"])
def test_rate_next_to_a_price_without_decimals(change):
    # In an export, "Expected rate" stands right before "Sold for". A spreadsheet writes 120.00 as 120.
    sale = {"Expected price": "120", "Expected currency": "EUR", "Expected rate": "1"}
    sale |= {"Sold for": "120", "Sold currency": "EUR", "Sold rate": "1", "Sold on": "2026-12-29"}
    line = DEVICE | sale
    names = [column.name for column in TABLES["devices"]]
    row = [line.get(name, "") for name in names]
    if change == "empty column":
        names, row = [*names, ""], [*row, ""]
    elif change == "last cells left out":
        row = row[:-4]
    upload, questions, _ = settle(read(csv_of([names, row])), {})
    assert filled(upload.tables["devices"][0]) == line | {"Expected price": "120.00", "Sold for": "120.00"}
    assert (upload.mistakes, questions) == ([], [])


@pytest.mark.parametrize(
    "text",
    [
        "Type;Model;Status;Price;Battery health;Note\nLaptop;A;Arrived;12;50\n",  # a comma cannot split this one
        "Type,Model,Status,Price,Battery health,Note\nLaptop,A,Arrived,12.00,50\n",
        "Type,Model,Status,Price,Currency,Note\nLaptop,A,Arrived,12,EUR\n",
    ],
)
def test_short_line_with_a_clear_amount(text):
    assert settle(read(text.encode()), {})[0].tables["devices"][0].cells["Price"] == "12.00"


def test_question_about_an_amount_that_can_be_split():
    # This can be a price of 12 and a battery of 50, or a price of 12,50 in a line without the last cell.
    lines = ["Type,Model,Status,Price,Battery health", "Laptop,A,Arrived,,90"]
    lines += ["Laptop,B,Arrived,12,50", "Laptop,C,Arrived,1,200"]
    upload = read("\n".join(lines).encode())
    answers = {"two": "Price 12, Battery health 50", "one": "Price 12,50"}
    question = Question("devices-split-Price", "What does 12,50 mean in line 3 of devices.csv?", answers)
    for given in ({}, {"devices-split-Price": "both"}):
        assert settle(upload, given)[1:] == ([question], [])

    settled, questions, _ = settle(upload, {"devices-split-Price": "two"})
    assert (questions, settled.mistakes) == ([], [])
    found = [(line.cells["Price"], line.cells["Battery health"]) for line in settled.tables["devices"]]
    assert found == [("", "90"), ("12.00", "50"), ("1.00", "200")]

    settled, questions, _ = settle(upload, {"devices-split-Price": "one"})
    wrong = "This amount is split in two. Write 12.50 with a point, and 12 as 12.00."
    assert questions == []
    assert settled.mistakes == [Mistake("devices", line, "Price", wrong) for line in (3, 4)]


def test_question_about_a_price_next_to_its_rate():
    # This can be 12 at 50, or 12,50 at 61.5 without the last cell.
    upload = read(b"Type,Model,Status,Currency,Price,Rate,Note\nLaptop,A,Arrived,EUR,12,50,61.5\n")
    [question] = settle(upload, {})[1]
    assert question.answers == {"two": "Price 12, Rate 50", "one": "Price 12,50"}


def test_one_question_for_each_pair_of_columns():
    lines = ["Type,Model,Status,Rate,Drive GB,Price,Battery health"]
    lines += ["Laptop,A,Arrived,1,256,300.00,90", "Laptop,A,Arrived,1,256,12,50"]
    upload = read("\n".join(lines).encode())
    assert [(question.name, question.text) for question in settle(upload, {})[1]] == [
        ("devices-split-Rate", "What does 1,256 mean in line 2 of devices.csv?"),
        ("devices-split-Price", "What does 12,50 mean in line 3 of devices.csv?"),
    ]
    # An answer says nothing about the other columns.
    assert [question.name for question in settle(upload, {"devices-split-Rate": "two"})[1]] == ["devices-split-Price"]
    settled, questions, _ = settle(upload, {"devices-split-Rate": "two", "devices-split-Price": "one"})
    assert questions == []
    assert [(mistake.line, mistake.column) for mistake in settled.mistakes] == [(3, "Price")]


@pytest.mark.parametrize("column", ["Drive GB", "Serial number or IMEI", "Lot", "My shelf", "Cost"])
def test_question_names_the_next_column(column):
    upload = read(f"Type,Model,Status,Rate,{column}\nLaptop,A,Arrived,61,4950\n".encode())
    [question] = settle(upload, {})[1]
    assert question.answers == {"two": f"Rate 61, {column} 4950", "one": "Rate 61,4950"}


@pytest.mark.parametrize(
    "text",
    [
        "Type;Model;Status;Price;Battery health\nLaptop;A;Arrived;12;50\n",  # a comma cannot split this one
        "Type,Model,Status,Price,Battery health\nLaptop,A,Arrived,12.00,50\n",
        "Type,Model,Status,Price,Battery health\nLaptop,A,Arrived,12,\n",
        "Type,Model,Status,Price,Bought on\nLaptop,A,Arrived,12,2026-12-24\n",
    ],
)
def test_no_question_about_a_clear_amount(text):
    upload, questions, _ = settle(read(text.encode()), {})
    assert (upload.tables["devices"][0].cells["Price"], questions, upload.mistakes) == ("12.00", [], [])


def test_files_in_a_zip_and_alone():
    devices, costs = file_of({}), file_of({}, needed=COST, sign=";")
    zipped = zip_of({"devices.csv": devices, "My Costs.CSV": costs})
    assert read(zipped) == read(devices, costs)
    assert read(zip_of({"a.csv": devices}), costs) == read(devices, costs)


def test_empty_files_next_to_a_full_one():
    # An app without costs has a costs.csv without lines.
    target = BytesIO()
    write_templates(target, comma=True)
    with ZipFile(target) as zipped:
        files = {name: zipped.read(name) for name in zipped.namelist()}
    upload = read(zip_of(files | {"devices.csv": file_of({})}))
    assert {table: len(lines) for table, lines in upload.tables.items()} == dict.fromkeys(TABLES, 0) | {"devices": 1}


PROBLEMS = {
    "nothing": ([], "Choose a file first."),
    "empty": ([b""], NO_LINES),
    "only the mark": ([b"\xef\xbb\xbf"], NO_LINES),
    "only empty lines": ([b"\r\n\r\n"], NO_LINES),
    "only names": ([device_template(comma=True)], NO_LINES),
    "names and empty cells": ([b"Type;Model;Status\r\n;;\r\n; ;\r\n"], NO_LINES),
    "empty zip": ([zip_of({})], NO_LINES),
    "too large": ([file_of({"Note": "x" * MOST_BYTES})], TOO_LARGE),
    "too large together": ([file_of({}), b"x" * (MOST_BYTES - 10)], TOO_LARGE),
    "too large unpacked": ([zip_of({"devices.csv": b"x" * (MOST_BYTES + 1)})], TOO_LARGE),
    "too large unpacked together": ([zip_of({"a.csv": file_of({}), "b.csv": b"x" * MOST_BYTES})], TOO_LARGE),
    "too many lines": ([file_of(*[{}] * (MOST_LINES + 1))], TOO_MANY),
    "too many lines together": ([file_of(*[{}] * MOST_LINES), file_of({}, needed=COST)], TOO_MANY),
    "xlsx": ([zip_of({"[Content_Types].xml": "<x/>", "xl/workbook.xml": "<x/>"})], SPREADSHEET),
    "ods": ([zip_of({"mimetype": "application/vnd.oasis.opendocument.spreadsheet", "a.xml": ""})], SPREADSHEET),
    "xls": ([b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + bytes(600)], SPREADSHEET),
    "docx": ([zip_of({"[Content_Types].xml": "<x/>", "word/document.xml": "<x/>"})], NOT_READABLE),
    "zero bytes": ([file_of({"Note": "a\0b"})], NOT_READABLE),
    "photo": ([b"\xff\xd8\xff\xe0\x10JFIF" + b"\x80" * 50], NOT_READABLE),
    "pdf": ([b"%PDF-1.7\nType,Model,Status\n"], NOT_READABLE),
    "cut zip": ([zip_of({"devices.csv": file_of({})})[:-30]], NOT_READABLE),
    "zip with an unusual packing": ([zip_of({"devices.csv": file_of({})}, ZIP_BZIP2)], NOT_READABLE),
    "zip in a zip": ([zip_of({"a.csv": zip_of({"devices.csv": file_of({})})})], NOT_READABLE),
    "windows-1251": (["Type,Model,Status\nLaptop,Лаптоп,Arrived\n".encode("cp1251")], LETTERS),
    "utf-16": (["Type,Model,Status\nLaptop,A,Arrived\n".encode("utf-16")], LETTERS),
    "other columns": ([b"Name,Email,Phone\nA,B,C\n"], UNKNOWN),
    "another separator": ([b"Type\tModel\tStatus\nLaptop\tA\tArrived\n"], UNKNOWN),
    "no names": ([b"Laptop,Dell,Arrived\n"], UNKNOWN),
    "no model": ([b"Type,Brand,Status,Price\nLaptop,Dell,Arrived,5\n"], 'devices.csv has no column "Model".'),
    "same file twice": ([file_of({}), file_of({})], "devices.csv is there twice."),
    "same file twice in a zip": ([zip_of({"a.csv": file_of({}), "b.csv": file_of({})})], "devices.csv is there twice."),
    "same column twice": (
        [b"Type,Model,Status,Price,PRICE\nLaptop,A,Arrived,1,2\n"],
        'The column "Price" is there twice.',
    ),
    "quote that is never closed": (
        [b'Type,Model,Status\nLaptop,A,Arrived\n\nLaptop,"Dell 14,Arrived\nLaptop,B,Arrived\n'],
        "Line 4 cannot be read. Check its quotes and its number of columns.",
    ),
    "quote in the names": (
        [b'Type,"Model,Status\nLaptop,A,Arrived\n'],
        "Line 1 cannot be read. Check its quotes and its number of columns.",
    ),
    "text after a quote": (
        [b'Type,Model,Status\nLaptop,"Dell" 14,Arrived\n'],
        "Line 2 cannot be read. Check its quotes and its number of columns.",
    ),
    "too many cells": (
        [b"Type,Model,Status\nLaptop,A,Arrived\nLaptop,A,Arrived,x\n"],
        "Line 3 cannot be read. Check its quotes and its number of columns.",
    ),
    "broken line in one of two files": (
        [file_of({}), file_of({}, needed=COST) + b"a,b,c,d,e\n"],
        "costs.csv: Line 3 cannot be read. Check its quotes and its number of columns.",
    ),
}


@pytest.mark.parametrize(("content", "text"), PROBLEMS.values(), ids=PROBLEMS)
def test_file_that_cannot_be_used(content, text):
    assert problem(*content) == text


def test_locked_zip():
    # Python cannot lock a ZIP. So this sets the mark for it, in front of the file and in the list at the end.
    content = bytearray(zip_of({"devices.csv": file_of({})}))
    content[6] |= 1
    content[content.index(b"PK\x01\x02") + 8] |= 1
    assert problem(bytes(content)) == NOT_READABLE


@pytest.mark.parametrize("name", ["phones of a buyer.csv", "mimetype"])
def test_zip_that_names_a_file_twice(name, recwarn):
    # Python warns about it with the name of the file, and a warning ends up in the log.
    content = zip_of({name: file_of({})})
    start, end = content.index(b"PK\x01\x02"), content.index(b"PK\x05\x06")
    entry, tail = content[start:end], bytearray(content[end:])
    tail[8:12] = b"\2\0\2\0"
    tail[12:16] = (2 * len(entry)).to_bytes(4, "little")
    assert problem(content[:start] + entry * 2 + bytes(tail)) == NOT_READABLE
    assert [str(warning.message) for warning in recwarn] == []


def test_damaged_files_only_give_a_problem():
    # Whatever is broken in a file, the page needs a text for it and not an error.
    chance = random.Random(8)
    for good in (zip_of({"devices.csv": file_of(*[{}] * 20)}), file_of(*[{"Note": 'a "b"\nc'}] * 20)):
        for _ in range(1500):
            content = bytearray(good)
            for _ in range(chance.randint(1, 4)):
                content[chance.randrange(len(content))] = chance.randrange(256)
            try:
                settle(read(bytes(content)), {})
            except FileProblem as caught:
                assert caught.text


def test_largest_files_that_work():
    lines = [{"Note": "x" * 100}] * (MOST_LINES - 1)
    upload = read(file_of(*lines), file_of({}, needed=COST))
    assert (len(upload.tables["devices"]), len(upload.tables["costs"])) == (MOST_LINES - 1, 1)
    padded = file_of({}).ljust(MOST_BYTES, b"\n")
    assert len(read(padded).tables["devices"]) == 1


def test_zip_that_gets_huge():
    target = BytesIO()
    with ZipFile(target, "w", ZIP_DEFLATED) as zipped, zipped.open("devices.csv", "w") as member:
        for _ in range(300):
            member.write(b"a" * 1_000_000)
    content = target.getvalue()
    assert len(content) < 500_000
    tracemalloc.start()
    try:
        assert problem(content) == TOO_LARGE
        assert tracemalloc.get_traced_memory()[1] < 20_000_000
    finally:
        tracemalloc.stop()


@pytest.mark.parametrize("name", ["../x.csv", "/x.csv", "folder/x.csv", "..\\x.csv", "photo.jpg", "settings.db"])
def test_zip_with_other_files(name, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    before = sorted(os.walk(tmp_path.parent))
    costs = file_of({}, needed=COST)
    assert problem(zip_of({"devices.csv": file_of({}), name: costs})) == NOT_READABLE
    assert sorted(os.walk(tmp_path.parent)) == before


# What numbers and dates mean


VALUES = [
    ("Got on", ["2026-12-24", "24.12.2026", "3.4.2026", "2026-4-3", " 24.12.2026 ", ""], {},
     ["2026-12-24", "2026-12-24", "2026-04-03", "2026-04-03", "2026-12-24", ""]),
    ("Got on", ["03/04/2026", "24/12/2026", "3-4-2026"], {}, ["2026-04-03", "2026-12-24", "2026-04-03"]),
    ("Got on", ["03/04/2026", "12/24/2026"], {}, ["2026-03-04", "2026-12-24"]),
    ("Got on", ["24-12-2026"], {}, ["2026-12-24"]),
    # What the file says counts more than an answer.
    ("Got on", ["03/04/2026", "24/12/2026"], {"devices-day": "month"}, ["2026-04-03", "2026-12-24"]),
    ("Got on", ["24/12/2026", "12/24/2026", "03/04/2026", "2026-12-24"], {"devices-day": "day"},
     [BOTH_ORDERS, BOTH_ORDERS, BOTH_ORDERS, "2026-12-24"]),
    ("Got on", ["03/04/2026"], {}, ["03/04/2026"]),
    ("Got on", ["03/04/2026"], {"devices-day": "day"}, ["2026-04-03"]),
    ("Got on", ["03/04/2026"], {"devices-day": "month"}, ["2026-03-04"]),
    ("Got on", ["04/04/2026"], {}, ["2026-04-04"]),
    ("Got on", ["24/12/26", "24.12.26", "24-12-26"], {}, [FOUR_DIGITS] * 3),
    # Not a date in any way. The form says so, and it says nothing about the other dates.
    ("Got on", ["31/31/2026", "00/05/2026", "yesterday", "24/12/2026"], {},
     ["31/31/2026", "00/05/2026", "yesterday", "2026-12-24"]),
    ("Got on", ["31.02.2026"], {}, ["2026-02-31"]),
    ("Price", ["12.5", "12,50", "1.234,50", "1,234.50", "1 234,50", "1\u00a0234", "12", "1.234.567", " 7 ", ""], {},
     ["12.50", "12.50", "1234.50", "1234.50", "1234.50", "1234.00", "12.00", "1234567.00", "7.00", ""]),
    ("Price", ["1.200", "12,50"], {}, ["1200.00", "12.50"]),
    ("Price", ["1,200", "12.50"], {}, ["1200.00", "12.50"]),
    ("Price", ["1.200", "1.234,50"], {}, ["1200.00", "1234.50"]),
    # Clear amounts with the same sign for decimals, with both, or with none: a question.
    ("Price", ["1.200", "12.50"], {}, ["1.200", "12.50"]),
    ("Price", ["1.200", "12.50", "12,50"], {}, ["1.200", "12.50", "12.50"]),
    ("Price", ["1.200", "15"], {}, ["1.200", "15.00"]),
    ("Price", ["1.200", "1.234"], {"devices-dot": "thousands"}, ["1200.00", "1234.00"]),
    ("Price", ["1.200", "33.333"], {"devices-dot": "decimals"}, ["1.20", TWO_DECIMALS]),
    ("Price", ["1,200", "33,333"], {"devices-comma": "decimals"}, ["1.20", TWO_DECIMALS]),
    # Nobody writes 0.500 or 1234.500 for thousands.
    ("Price", ["0.500", "1234,500", "33.3333333", "1234.567"], {}, ["0.50", "1234.50", TWO_DECIMALS, TWO_DECIMALS]),
    # The form says what is wrong with these.
    ("Price", ["12 EUR", "-5", "1.2.3", "999999999999"], {}, ["12 EUR", "-5", "1.2.3", "999999999999"]),
    # A dot or a comma in a rate always starts the decimals.
    ("Rate", ["61,5", "61.500", "1,200"], {}, ["61,5", "61.500", "1,200"]),
]  # fmt: skip


@pytest.mark.parametrize(("column", "cells", "answers", "expected"), VALUES)
def test_values(column, cells, answers, expected):
    assert column_of(column, cells, answers)[0] == expected


def test_settle_changes_nothing_in_the_upload():
    # The same upload is settled again after every answer.
    upload = read(file_of({"Got on": "03/04/2026", "Price": "1.200"}, {"Got on": "3/4/26", "Price": "5"}))
    first = settle(upload, {})
    settle(upload, {"devices-day": "month", "devices-dot": "decimals"})
    assert settle(upload, {}) == first
    assert upload.tables["devices"][0].cells["Got on"] == "03/04/2026"
    assert upload.mistakes == []


def test_one_question_per_file():
    days = [{"Got on": f"{day:02}/04/2026"} for day in range(1, 11)] * 3
    costs = [{"Date": "05/06/2026", "Amount": "1,200"}]
    upload = read(file_of(*days[2:]), file_of(*costs, needed=COST))
    _, questions, notes = settle(upload, {})
    assert questions == [
        Question(
            "devices-day", "What does 03/04/2026 mean in devices.csv?", {"day": "3 April 2026", "month": "4 March 2026"}
        ),
        Question("costs-day", "What does 05/06/2026 mean in costs.csv?", {"day": "5 June 2026", "month": "6 May 2026"}),
        Question("costs-comma", "What does 1,200 mean in costs.csv?", {"thousands": "1200", "decimals": "1.20"}),
    ]
    assert notes == []


def test_clear_dates_in_one_file_say_nothing_about_another():
    upload = read(file_of({"Got on": "24/12/2026"}), file_of({"Date": "03/04/2026"}, needed=COST))
    assert [question.name for question in settle(upload, {})[1]] == ["costs-day"]


def test_both_signs_are_two_questions():
    # Here 1.200 and 1,200 cannot both be 1200, so one answer is not enough.
    _, questions = column_of("Price", ["1.200", "33,333"], {"devices-dot": "thousands"})
    assert questions == [
        Question("devices-comma", "What does 33,333 mean in devices.csv?", {"thousands": "33333", "decimals": "33.333"})
    ]


@pytest.mark.parametrize("answer", ["", "year", "3 April 2026"])
def test_answer_that_does_not_exist(answer):
    cells, questions = column_of("Got on", ["03/04/2026"], {"devices-day": answer, "devices-year": "day"})
    assert cells == ["03/04/2026"]
    assert [question.name for question in questions] == ["devices-day"]


def test_says_how_dates_were_read():
    def notes(*days, **answers):
        return settle(read(file_of(*({"Got on": day} for day in days))), answers)[2]

    assert notes("2026-12-24", "24.12.2026", "04/04/2026") == []
    assert notes("03/04/2026", "24/12/2026") == ["Dates in devices.csv have the day first: 03/04/2026 is 3 April 2026."]
    assert notes("03/04/2026", "12/24/2026") == [
        "Dates in devices.csv have the month first: 03/04/2026 is 4 March 2026."
    ]
    assert notes("30/02/2026", "24/12/2026") == [
        "Dates in devices.csv have the day first: 24/12/2026 is 24 December 2026."
    ]
    assert notes("30/02/2026") == []
    assert notes("03/04/2026", **{"devices-day": "month"}) == [
        "Dates in devices.csv have the month first: 03/04/2026 is 4 March 2026."
    ]


# Serial numbers


@pytest.mark.parametrize(
    "cell",
    ["3.5E+14", "3,56938E+14", "3.5e14", "1E+14", "356938035643809.0", "356938035643809,00", " 3.5E+14 "],
)
def test_damaged_imei(cell):
    upload = read(file_of({}, {"Serial number or IMEI": cell}))
    text = f"A spreadsheet damaged this number: {cell.strip()}. Type it again in a column with text format."
    assert upload.mistakes == [Mistake("devices", 3, "Serial number or IMEI", text)]
    assert settle(upload, {})[0].mistakes == upload.mistakes


def test_serial_that_only_looks_damaged():
    cells = ["'12E5", "PF2E14", "'12.0", "'3.5E+14", "356938035643809", "35-693803-564380-9", "1.5", "5CD12E+5"]
    upload = read(file_of(*({"Serial number or IMEI": cell} for cell in cells)))
    assert upload.mistakes == []
    found = [line.cells["Serial number or IMEI"] for line in upload.tables["devices"]]
    assert found == ["12E5", "PF2E14", "12.0", "3.5E+14", *cells[4:]]
    # Other texts can look like anything.
    assert read(file_of({"Model": "3.5E+14", "Note": "12.0"})).mistakes == []
