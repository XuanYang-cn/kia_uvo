"""Static public contract tests for the two refresh services."""

from __future__ import annotations

import json
from pathlib import Path

import yaml


REFRESH_SERVICES = ("update", "force_update")

SHIPPED_LOCALE_REFRESH_CONTRACT = {
    "da": {
        "force_refresh": (
            "Mindste alder på køretøjsdata for manuel tvangsopdatering (min.); "
            "lavere værdier kan øge forbruget af 12 V-batteriet og risikoen for "
            "at ramme producentens kontogrænser"
        ),
        "force_update": (
            "Væk kun det valgte køretøj, og anmod om nyere data. Dette kan "
            "belaste 12 V-batteriet, udløse producentens kontogrænser og "
            "garanterer ikke nyere data eller data i realtid."
        ),
        "device_id": "Påkrævet mål: det valgte Kia Uvo-køretøj",
    },
    "de": {
        "force_refresh": (
            "Mindestalter der Fahrzeugdaten für eine manuell erzwungene "  # codespell:ignore manuell
            "Aktualisierung (Min.); niedrigere Werte können die 12-V-Batterie "
            "stärker belasten und Kontolimits des Herstellers auslösen"
        ),
        "force_update": (
            "Nur das ausgewählte Fahrzeug aufwecken und neuere Daten anfordern. "
            "Dies kann die 12-V-Batterie belasten, Kontolimits des Herstellers "
            "auslösen und garantiert weder neuere Daten noch Echtzeitdaten."
        ),
        "device_id": "Erforderliches Ziel: ausgewähltes Kia-Uvo-Fahrzeug",
    },
    "en": {
        "force_refresh": (
            "Minimum Vehicle Data Age for Manual Force Refresh (min); lower "
            "values can increase 12V battery use and manufacturer account limits"
        ),
        "force_update": (
            "Wake only the selected vehicle and request newer data. This may "
            "consume the 12V battery, trigger manufacturer account limits, and "
            "does not guarantee newer or real-time data."
        ),
        "device_id": "Required target Kia Uvo vehicle",
    },
    "es": {
        "force_refresh": (
            "Antigüedad mínima de los datos del vehículo para una actualización "
            "forzada manual (min); los valores más bajos pueden aumentar el "
            "consumo de la batería de 12 V y el riesgo de activar los límites de "
            "la cuenta del fabricante"
        ),
        "force_update": (
            "Despierta solo el vehículo seleccionado y solicita datos más "
            "recientes. Esto puede consumir la batería de 12 V, activar los "
            "límites de la cuenta del fabricante y no garantiza datos más "
            "recientes ni en tiempo real."
        ),
        "device_id": "Destino obligatorio: vehículo Kia Uvo seleccionado",
    },
    "fi": {
        "force_refresh": (
            "Ajoneuvotietojen vähimmäisikä manuaalista pakotettua päivitystä "
            "varten (min); pienemmät arvot voivat lisätä 12 V:n akun kulutusta "
            "ja valmistajan tilirajoitusten laukeamisen riskiä"
        ),
        "force_update": (
            "Herätä vain valittu ajoneuvo ja pyydä uudempia tietoja. Tämä voi "
            "kuluttaa 12 V:n akkua, laukaista valmistajan tilirajoituksia eikä "
            "takaa uudempia tai reaaliaikaisia tietoja."
        ),
        "device_id": "Pakollinen kohde: valittu Kia Uvo -ajoneuvo",
    },
    "fr": {
        "force_refresh": (
            "Âge minimal des données du véhicule pour une actualisation forcée "
            "manuelle (min) ; des valeurs plus faibles peuvent augmenter "
            "l'utilisation de la batterie 12 V et le risque d'atteindre les "
            "limites du compte constructeur"
        ),
        "force_update": (
            "Réveiller uniquement le véhicule sélectionné et demander des "
            "données plus récentes. Cette action peut solliciter la batterie "
            "12 V, déclencher les limites du compte constructeur et ne garantit "
            "pas des données plus récentes ni en temps réel."
        ),
        "device_id": "Cible obligatoire : véhicule Kia Uvo sélectionné",
    },
    "hu": {
        "force_refresh": (
            "A járműadatok minimális kora kézi kényszerített frissítéshez (perc); "
            "az alacsonyabb értékek növelhetik a 12 V-os akkumulátor használatát "
            "és a gyártói fiókkorlátok elérésének kockázatát"
        ),
        "force_update": (
            "Csak a kiválasztott járművet ébressze fel, és kérjen újabb adatokat. "
            "Ez igénybe veheti a 12 V-os akkumulátort, aktiválhatja a gyártói "
            "fiókkorlátokat, és nem garantál újabb vagy valós idejű adatokat."
        ),
        "device_id": "Kötelező cél: a kiválasztott Kia Uvo jármű",
    },
    "it": {
        "force_refresh": (
            "Età minima dei dati del veicolo per l'aggiornamento forzato manuale "
            "(min); valori più bassi possono aumentare il consumo della batteria "
            "da 12 V e il rischio di raggiungere i limiti dell'account del "
            "produttore"
        ),
        "force_update": (
            "Riattiva solo il veicolo selezionato e richiedi dati più recenti. "
            "Questa operazione può consumare la batteria da 12 V, attivare i "
            "limiti dell'account del produttore e non garantisce dati più recenti "
            "o in tempo reale."
        ),
        "device_id": "Destinazione obbligatoria: veicolo Kia Uvo selezionato",
    },
    "nb": {
        "force_refresh": (
            "Minste alder på kjøretøydata for manuell tvangsoppdatering (min); "  # codespell:ignore manuell
            "lavere verdier kan øke bruken av 12 V-batteriet og risikoen for å "
            "utløse produsentens kontogrenser"
        ),
        "force_update": (
            "Vekk bare det valgte kjøretøyet og be om nyere data. Dette kan "
            "belaste 12 V-batteriet, utløse produsentens kontogrenser og "
            "garanterer ikke nyere data eller sanntidsdata."
        ),
        "device_id": "Påkrevd mål: valgt Kia Uvo-kjøretøy",
    },
    "nl": {
        "force_refresh": (
            "Minimale ouderdom van voertuiggegevens voor handmatig geforceerd "
            "vernieuwen (min); lagere waarden kunnen het gebruik van de 12V-accu "
            "en het risico op accountlimieten van de fabrikant verhogen"
        ),
        "force_update": (
            "Maak alleen het geselecteerde voertuig wakker en vraag nieuwere "
            "gegevens op. Dit kan de 12V-accu belasten, accountlimieten van de "
            "fabrikant activeren en garandeert geen nieuwere of realtime gegevens."
        ),
        "device_id": "Verplicht doel: geselecteerd Kia Uvo-voertuig",
    },
    "pl": {
        "force_refresh": (
            "Minimalny wiek danych pojazdu dla ręcznego wymuszonego odświeżenia "
            "(min); niższe wartości mogą zwiększyć zużycie akumulatora 12 V i "
            "ryzyko uruchomienia limitów konta producenta"
        ),
        "force_update": (
            "Wybudź tylko wybrany pojazd i poproś o nowsze dane. Może to zużywać "
            "akumulator 12 V, uruchomić limity konta producenta i nie gwarantuje "  # codespell:ignore akumulator
            "nowszych danych ani danych w czasie rzeczywistym."
        ),
        "device_id": "Wymagany cel: wybrany pojazd Kia Uvo",
    },
    "sv": {
        "force_refresh": (
            "Minsta ålder på fordonsdata för manuell tvångsuppdatering (min); "  # codespell:ignore manuell
            "lägre värden kan öka användningen av 12 V-batteriet och risken att "
            "utlösa tillverkarens kontogränser"
        ),
        "force_update": (
            "Väck endast det valda fordonet och begär nyare data. Detta kan "
            "belasta 12 V-batteriet, utlösa tillverkarens kontogränser och "
            "garanterar inte nyare data eller realtidsdata."
        ),
        "device_id": "Obligatoriskt mål: valt Kia Uvo-fordon",
    },
    "zh-Hans": {
        "force_refresh": "允许手动强制刷新所需的最短车辆数据陈旧时间（分钟）",
        "force_update": (
            "仅唤醒所选车辆并请求更新数据。此操作可能消耗 12V 电瓶、触发厂商账号限制，"
            "且不保证获得更新或实时数据。"
        ),
        "device_id": "必须明确选择的 KiaUvo 车辆",
    },
}

LOCALE_REFRESH_SEMANTICS = {
    "da": {
        "force_refresh": ("manuel", "lavere", "12 v", "kontogrænser"),
        "force_update": (
            "kun",
            "valgte",
            "nyere",
            "12 v",
            "kontogrænser",
            "garanterer ikke",
            "realtid",
        ),
        "device_id": ("påkrævet", "valgte"),
    },
    "de": {
        "force_refresh": (
            "manuell",  # codespell:ignore manuell
            "niedrigere",
            "12-v",
            "kontolimits",
        ),
        "force_update": (
            "nur",
            "ausgewählte",
            "neuere",
            "12-v",
            "kontolimits",
            "garantiert weder",
            "echtzeit",
        ),
        "device_id": ("erforderlich", "ausgewählt"),
    },
    "en": {
        "force_refresh": ("manual", "lower", "12v", "account limits"),
        "force_update": (
            "only",
            "selected",
            "newer",
            "12v",
            "account limits",
            "does not guarantee",
            "real-time",
        ),
        "device_id": ("required", "target"),
    },
    "es": {
        "force_refresh": ("manual", "más bajos", "12 v", "límites"),
        "force_update": (
            "solo",
            "seleccionado",
            "recientes",
            "12 v",
            "límites",
            "no garantiza",
            "tiempo real",
        ),
        "device_id": ("obligatorio", "seleccionado"),
    },
    "fi": {
        "force_refresh": (
            "manuaalista",
            "pienemmät",
            "12 v",
            "tilirajoitusten",
        ),
        "force_update": (
            "vain",
            "valittu",
            "uudempia",
            "12 v",
            "tilirajoituksia",
            "eikä takaa",
            "reaaliaikaisia",
        ),
        "device_id": ("pakollinen", "valittu"),
    },
    "fr": {
        "force_refresh": ("manuelle", "plus faibles", "12 v", "limites"),
        "force_update": (
            "uniquement",
            "sélectionné",
            "récentes",
            "12 v",
            "limites",
            "ne garantit pas",
            "temps réel",
        ),
        "device_id": ("obligatoire", "sélectionné"),
    },
    "hu": {
        "force_refresh": ("kézi", "alacsonyabb", "12 v", "fiókkorlát"),
        "force_update": (
            "csak",
            "kiválasztott",
            "újabb",
            "12 v",
            "fiókkorlát",
            "nem garantál",
            "valós idejű",
        ),
        "device_id": ("kötelező", "kiválasztott"),
    },
    "it": {
        "force_refresh": ("manuale", "più bassi", "12 v", "limiti"),
        "force_update": (
            "solo",
            "selezionato",
            "recenti",
            "12 v",
            "limiti",
            "non garantisce",
            "tempo reale",
        ),
        "device_id": ("obbligatoria", "selezionato"),
    },
    "nb": {
        "force_refresh": (
            "manuell",  # codespell:ignore manuell
            "lavere",
            "12 v",
            "kontogrenser",
        ),
        "force_update": (
            "bare",
            "valgte",
            "nyere",
            "12 v",
            "kontogrenser",
            "garanterer ikke",
            "sanntidsdata",
        ),
        "device_id": ("påkrevd", "valgt"),
    },
    "nl": {
        "force_refresh": ("handmatig", "lagere", "12v", "accountlimieten"),
        "force_update": (
            "alleen",
            "geselecteerde",
            "nieuwere",
            "12v",
            "accountlimieten",
            "garandeert geen",
            "realtime",
        ),
        "device_id": ("verplicht", "geselecteerd"),
    },
    "pl": {
        "force_refresh": ("ręcznego", "niższe", "12 v", "limitów"),
        "force_update": (
            "tylko",
            "wybrany",
            "nowsze",
            "12 v",
            "limity",
            "nie gwarantuje",
            "rzeczywistym",
        ),
        "device_id": ("wymagany", "wybrany"),
    },
    "sv": {
        "force_refresh": (
            "manuell",  # codespell:ignore manuell
            "lägre",
            "12 v",
            "kontogränser",
        ),
        "force_update": (
            "endast",
            "valda",
            "nyare",
            "12 v",
            "kontogränser",
            "garanterar inte",
            "realtidsdata",
        ),
        "device_id": ("obligatoriskt", "valt"),
    },
    "zh-Hans": {
        "force_refresh": ("手动", "最短"),
        "force_update": (
            "仅",
            "所选",
            "更新",
            "12v",
            "账号限制",
            "不保证",
            "实时",
        ),
        "device_id": ("必须", "选择"),
    },
}


def test_refresh_services_require_an_explicit_kia_device() -> None:
    """Service metadata must not invite an account-wide implicit target."""
    services = yaml.safe_load(
        Path("custom_components/kia_uvo/services.yaml").read_text(encoding="utf-8")
    )

    for service in REFRESH_SERVICES:
        assert services[service]["fields"]["device_id"]["required"] is True


def test_refresh_service_descriptions_are_selected_vehicle_only() -> None:
    """English and Chinese metadata distinguish cache checks from wake-ups."""
    paths = (
        Path("custom_components/kia_uvo/strings.json"),
        Path("custom_components/kia_uvo/translations/en.json"),
        Path("custom_components/kia_uvo/translations/zh-Hans.json"),
    )

    for path in paths:
        services = json.loads(path.read_text(encoding="utf-8"))["services"]
        assert "All vehicles on the same account" not in json.dumps(services)
        assert "device_id" in services["update"]["fields"]
        assert "device_id" in services["force_update"]["fields"]

    english = json.loads(paths[1].read_text(encoding="utf-8"))["services"]
    assert "without waking" in english["update"]["description"]
    assert "12V battery" in english["force_update"]["description"]
    assert "selected vehicle" in english["force_update"]["description"]


def test_all_shipped_locales_match_the_refresh_contract() -> None:
    """Every shipped locale must retain the reviewed refresh wording exactly."""
    translations = Path("custom_components/kia_uvo/translations")
    shipped_locales = {path.stem for path in translations.glob("*.json")}
    assert shipped_locales == set(SHIPPED_LOCALE_REFRESH_CONTRACT)

    for locale, expected in SHIPPED_LOCALE_REFRESH_CONTRACT.items():
        data = json.loads((translations / f"{locale}.json").read_text(encoding="utf-8"))
        actual = {
            "force_refresh": data["options"]["step"]["init"]["data"]["force_refresh"],
            "force_update": data["services"]["force_update"]["description"],
            "device_id": data["services"]["force_update"]["fields"]["device_id"][
                "description"
            ],
        }
        assert (
            data["services"]["update"]["fields"]["device_id"]["description"]
            == expected["device_id"]
        ), locale
        assert actual == expected, locale


def test_all_shipped_locales_express_the_refresh_semantics() -> None:
    """Reviewed markers keep threshold, scope, risk, freshness, and target explicit."""
    translations = Path("custom_components/kia_uvo/translations")

    for locale, field_markers in LOCALE_REFRESH_SEMANTICS.items():
        data = json.loads((translations / f"{locale}.json").read_text(encoding="utf-8"))
        fields = {
            "force_refresh": data["options"]["step"]["init"]["data"]["force_refresh"],
            "force_update": data["services"]["force_update"]["description"],
            "device_id": data["services"]["force_update"]["fields"]["device_id"][
                "description"
            ],
        }

        for field, markers in field_markers.items():
            value = fields[field].casefold()
            for marker in markers:
                assert marker.casefold() in value, (locale, field, marker)

        update_device_id = data["services"]["update"]["fields"]["device_id"][
            "description"
        ].casefold()
        for marker in field_markers["device_id"]:
            assert marker.casefold() in update_device_id, (locale, "update", marker)
