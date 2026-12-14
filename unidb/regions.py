"""Region of a country, worked out from its ISO code (UN M49 subregions; the Baltic states are
their own region because Kahrabo works there). Nobody types regions by hand."""
from __future__ import annotations

_REGIONS = {
    "Central Asia": "KZ KG TJ TM UZ",
    "Baltic states": "EE LV LT",
    "Northern Europe": "DK FI IS IE NO SE GB FO AX SJ IM JE GG",
    "Western Europe": "AT BE FR DE LI LU MC NL CH",
    "Southern Europe": "AL AD BA HR GI GR VA IT MT ME MK PT SM RS SI ES XK CY",
    "Eastern Europe": "BY BG CZ HU MD PL RO RU SK UA",
    "Western Asia": "AM AZ BH GE IQ IL JO KW LB OM PS QA SA SY TR AE YE",
    "Southern Asia": "AF BD BT IN IR MV NP PK LK",
    "Eastern Asia": "CN HK MO JP KP KR MN TW",
    "South-eastern Asia": "BN KH ID LA MY MM PH SG TH TL VN",
    "Northern Africa": "DZ EG LY MA SD TN EH",
    "Sub-Saharan Africa": ("AO BJ BW BF BI CV CM CF TD KM CG CD CI DJ GQ ER SZ ET GA GM GH GN GW KE LS LR "
                           "MG MW ML MR MU YT MZ NA NE NG RE RW SH ST SN SC SL SO ZA SS TZ TG UG ZM ZW"),
    "Northern America": "CA US BM GL PM",
    "Latin America and the Caribbean": ("AR BO BR CL CO EC FK GF GY PY PE SR UY VE BZ CR SV GT HN MX NI PA "
                                        "AG BS BB CU DM DO GD HT JM KN LC VC TT PR AW CW SX BQ KY TC VG VI AI MS GP MQ BL MF"),
    "Oceania": "AU NZ FJ PG SB VU NC PF WS TO KI FM MH NR PW TV CK NU GU MP AS",
}

REGION_OF: dict[str, str] = {code: region for region, codes in _REGIONS.items() for code in codes.split()}
REGIONS: list[str] = list(_REGIONS)


def region_of(code: str | None) -> str | None:
    return REGION_OF.get((code or "").upper())
