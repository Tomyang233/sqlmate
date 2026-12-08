import csv

import pytest

from scripts.normalize_olist import normalize_city, normalize_csv


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("são paulo", "sao paulo"),
        ("sa£o paulo", "sao paulo"),
        ("sãopaulo", "sao paulo"),
        ("santa barbara d´oeste", "santa barbara d'oeste"),
        ("santa bárbara d`oeste", "santa barbara d'oeste"),
        ("auriflama/sp", "auriflama"),
        ("sbc/sp", "sao bernardo do campo"),
        ("rio de janeiro \\rio de janeiro", "rio de janeiro"),
        ("novo hamburgo, rio grande do sul, brasil", "novo hamburgo"),
        ("são joão do pau d%26apos%3balho", "sao joao do pau d'alho"),
        ("florian&oacute;polis", "florianopolis"),
        ("4º centenario", "4o centenario"),
        ("maceia³", "maceio"),
        ("´teresopolis", "teresopolis"),
        ("jacaré (cabreúva)", "jacare"),
        ("praia grande (fundão) - distrito", "praia grande"),
        ("sao  paulo", "sao paulo"),
        ("  Salvador ", "salvador"),
        ("* cidade", None),
        ("sp", None),
        ("vendas@creditparts.com.br", None),
        (None, None),
        ("", None),
    ],
)
def test_normalize_city(raw, expected):
    assert normalize_city(raw) == expected


@pytest.mark.parametrize(
    "raw",
    ["são paulo", "santa barbara d´oeste", "sbc/sp", "* cidade", None],
)
def test_normalize_city_is_idempotent(raw):
    once = normalize_city(raw)
    assert normalize_city(once) == once


def test_normalize_csv_only_changes_city_column(tmp_path):
    raw = tmp_path / "in.csv"
    out = tmp_path / "out.csv"
    raw.write_text(
        "\ufeffcustomer_id,customer_city,customer_state\n"
        "a1,são paulo,SP\n"
        "a2,rio de janeiro,RJ\n"
        "a3,sp,SP\n",
        encoding="utf-8",
    )

    stats = normalize_csv(raw, out, "customer_city")

    assert stats.rows == 3
    assert stats.changed == 2
    assert stats.nulls == 1
    assert stats.distinct_before == 3
    assert stats.distinct_after == 3

    with out.open(encoding="utf-8", newline="") as handle:
        rows = list(csv.DictReader(handle))
    assert rows == [
        {"customer_id": "a1", "customer_city": "sao paulo", "customer_state": "SP"},
        {"customer_id": "a2", "customer_city": "rio de janeiro", "customer_state": "RJ"},
        {"customer_id": "a3", "customer_city": "", "customer_state": "SP"},
    ]
