from __future__ import annotations

import re
from dataclasses import dataclass

# The recipient is the unlabeled line above the detail rows, separate from the sender.
_TRANSFER_LAYOUT = re.compile(
    r"^Перевод успешно соверш[её]н\n"
    r"(?P<amount>[0-9][0-9 .,]*)(?:₸|[TТ])\n"
    r"(?P<recipient>[^\W\d_]+(?:[-'’ .]+[^\W\d_]+)*\.?)\n"
    r"Тип перевода(?: [^\n]+)?\n"
    r"№ квитанции (?P<receipt_head>[0-9]+)(?:\n(?P<receipt_tail>[0-9]+))?\n"
    r"Дата и время (?P<timestamp>[0-9]{2}\.[0-9]{2}\.[0-9]{4} [0-9]{2}:[0-9]{2})(?:\nпо Астане)?\n"
    r"Комиссия(?: [^\n]+)?\n"
    r"Отправитель(?: [^\n]+)?\n"
    r"Откуда Kaspi Gold\Z",
    re.IGNORECASE | re.MULTILINE,
)
_MIN_FIELD_CONFIDENCE = 80


@dataclass(frozen=True)
class _Word:
    text: str
    left: int
    top: int
    width: int
    height: int
    confidence: float

    @property
    def center_y(self) -> float:
        return self.top + self.height / 2

    @property
    def right(self) -> int:
        return self.left + self.width


def _receipt_rows(tsv: str) -> list[list[_Word]]:
    words: list[_Word] = []
    for line in tsv.splitlines():
        columns = line.split("\t", 11)
        if columns[0] != "5":
            continue
        if len(columns) != 12 or columns[1] != "1":
            return []
        text = " ".join(columns[11].split())
        if not text:
            continue
        try:
            left, top, width, height = map(int, columns[6:10])
            confidence = float(columns[10])
        except ValueError:
            return []
        if min(left, top) < 0 or min(width, height) <= 0 or not 0 <= confidence <= 100:
            return []
        words.append(_Word(text, left, top, width, height, confidence))

    # OCR can put the label and right-aligned value in separate blocks on the same row.
    rows: list[list[_Word]] = []
    for word in sorted(words, key=lambda word: word.center_y):
        if rows:
            first = rows[-1][0]
            if abs(word.center_y - first.center_y) <= min(word.height, first.height) * 0.6:
                rows[-1].append(word)
                continue
        rows.append([word])
    return [sorted(row, key=lambda word: word.left) for row in rows]


def extract_kaspi_receipt_text(tsv: str) -> str | None:
    """Map the Russian Kaspi Gold transfer layout to the verifier's labeled fields."""
    rows = _receipt_rows(tsv)
    text = "\n".join(" ".join(word.text for word in row) for row in rows)
    match = _TRANSFER_LAYOUT.search(text)
    if match is None:
        return None

    field_names = ("amount", "recipient", "receipt_head", "receipt_tail", "timestamp")
    field_rows = {
        field: rows[text.count("\n", 0, match.start(field))]
        for field in field_names
        if match[field] is not None
    }
    if any(word.confidence < _MIN_FIELD_CONFIDENCE for row in field_rows.values() for word in row):
        return None

    # The optional continuation belongs to the receipt number only if their right edges align.
    if "receipt_tail" in field_rows:
        head = field_rows["receipt_head"][-1]
        tail = field_rows["receipt_tail"][-1]
        if abs(head.right - tail.right) > head.height:
            return None
    receipt_number = match["receipt_head"] + (match["receipt_tail"] or "")
    if len(receipt_number) != 18:
        return None

    amount_word = field_rows["amount"][0]
    recipient_word = field_rows["recipient"][0]
    if abs(amount_word.left - recipient_word.left) > recipient_word.height:
        return None

    return "\n".join(
        (
            "Kaspi Gold",
            "Перевод успешно совершен",
            f"Сумма: {match['amount'].strip()} ₸",
            f"Получатель: {match['recipient']}",
            f"№ квитанции {receipt_number}",
            match["timestamp"],
        )
    )
