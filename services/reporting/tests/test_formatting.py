from datetime import date

from reporting.config import AmountSettings
from reporting.formatting import (
    NBSP,
    clean_description,
    currency_label,
    format_amount,
    format_date,
    format_number,
    format_percent,
    format_percent_int,
)

T = AmountSettings()


def test_devise():
    assert currency_label("XOF") == "F CFA"
    assert currency_label("xof ") == "F CFA"
    assert currency_label("EUR") == "EUR"


def test_montants_abreges():
    assert format_amount(9_000_000_000, "XOF", T) == "9 000 000 000 F CFA (9,0 Md F CFA)"
    assert format_amount(400_000_000, "XOF", T) == "400 000 000 F CFA (400,0 M F CFA)"
    assert format_amount(1_250_000, "XOF", T) == "1 250 000 F CFA (1,3 M F CFA)"  # arrondi commercial
    assert format_amount(1_000_000_000, "EUR", T) == "1 000 000 000 EUR (1,0 Md EUR)"


def test_montants_sans_abreviation():
    assert format_amount(999_999, "XOF", T) == "999 999 F CFA"
    assert format_amount(0, "XOF", T) == "0 F CFA"
    assert format_amount(1234.5, "EUR", T) == "1 234,50 EUR"


def test_montant_negatif():
    assert format_amount(-2_500_000, "XOF", T) == "-2 500 000 F CFA (-2,5 M F CFA)"


def test_seuils_parametrables():
    seuils = AmountSettings(billion=1e12, million=1e3)
    assert format_amount(9_000_000_000, "XOF", seuils) == "9 000 000 000 F CFA (9 000 000,0 M F CFA)"


def test_pourcentages():
    assert format_percent(84.5) == f"84,5{NBSP}%"
    assert format_percent(84.45) == f"84,5{NBSP}%"
    assert format_percent(0) == f"0,0{NBSP}%"
    assert format_percent_int(39.5) == f"40{NBSP}%"
    assert format_percent_int(100) == f"100{NBSP}%"


def test_nombre():
    assert format_number(-0.04, 1) == "0,0"
    assert format_number(1234567.891, 2) == "1 234 567,89"


def test_date():
    assert format_date(date(2026, 3, 5)) == "05/03/2026"


def test_description_html():
    html = "<h2>Objectifs</h2><p>Déployer&nbsp;la <b>fibre</b> &amp; le Wi-Fi.</p><ul><li>Dakar</li><li>Thiès</li></ul>"
    assert clean_description(html) == "Objectifs\nDéployer la fibre & le Wi-Fi.\nDakar\nThiès"


def test_description_br_espaces_scripts():
    assert clean_description("Ligne 1<br/>   Ligne   2<script>alert(1)</script>") == "Ligne 1\nLigne 2"
    assert clean_description("a<br><br><br><br>b") == "a\n\nb"
    assert clean_description("&lt;b&gt; reste du texte") == "<b> reste du texte"
    assert clean_description("  <p> </p> ") is None
    assert clean_description(None) is None


def test_description_tronquee():
    texte = clean_description("x" * 2000)
    assert len(texte) == 1500
    assert texte.endswith("…")
    assert clean_description("y" * 1500) == "y" * 1500
