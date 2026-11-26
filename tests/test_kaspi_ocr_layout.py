import pytest

from bot.services.kaspi_ocr_layout import extract_kaspi_receipt_text


def receipt_tsv(*, recipient="Пример А.", receipt_tail="90", amount="325 ₸", status="Перевод успешно совершен"):
    lines = [
        (160, 350, status),
        (160, 398, amount),
        (160, 546, recipient),
        (160, 648, "Тип перевода"),
        (530, 649, "Перевод..."),
        (160, 709, "№ квитанции"),
        (424, 710, "1234567890123456"),
        (622, 741, receipt_tail),
        (160, 797, "Дата и время"),
        (453, 798, "06.05.2025 11:24"),
        (160, 830, "по Астане"),
        (160, 887, "Комиссия"),
        (615, 888, "0 ₸"),
        (160, 945, "Отправитель"),
        (535, 947, "Другой Б."),
        (160, 1009, "Откуда"),
        (523, 1009, "Kaspi Gold"),
    ]
    header = "level\tpage_num\tblock_num\tpar_num\tline_num\tword_num\tleft\ttop\twidth\theight\tconf\ttext"
    output = [header]
    for block, (left, top, line) in enumerate(lines, start=1):
        for word_num, word in enumerate(line.split(), start=1):
            width = len(word) * 13
            output.append(f"5\t1\t{block}\t1\t1\t{word_num}\t{left}\t{top}\t{width}\t20\t96.0\t{word}")
            left += width + 7
    return "\n".join(output)


@pytest.mark.parametrize("currency", ["₸", "T", "Т"])
def test_extracts_russian_kaspi_image_receipt_and_joins_wrapped_number(currency):
    assert extract_kaspi_receipt_text(receipt_tsv(amount=f"325 {currency}")) == (
        "Kaspi Gold\n"
        "Перевод успешно совершен\n"
        "Сумма: 325 ₸\n"
        "Получатель: Пример А.\n"
        "№ квитанции 123456789012345690\n"
        "06.05.2025 11:24"
    )


@pytest.mark.parametrize("fields", [
    {"recipient": ""},
    {"receipt_tail": "9Z"},
    {"receipt_tail": ""},
    {"amount": "325 USD"},
    {"status": "Перевод отменен"},
])
def test_unknown_or_incomplete_receipt_layout_fails_closed(fields):
    assert extract_kaspi_receipt_text(receipt_tsv(**fields)) is None
