from app import normalize


def test_gear_names_aus_dict_mit_gearlist():
    raw = {"gearList": [{"displayName": "Liegerad M9"}, {"customMakeModel": "Canyon Grizl"}]}
    assert normalize.gear_names(raw) == ["Liegerad M9", "Canyon Grizl"]


def test_gear_names_v2_liste_und_leere_werte():
    raw = [{"gearMakeName": "Garmin", "gearModelName": "Other"}, {"name": "Other"}, {"name": "Stadtrad"}]
    assert normalize.gear_names(raw) == ["Garmin", "Stadtrad"]


def test_gear_names_leer():
    assert normalize.gear_names(None) == []
    assert normalize.gear_names({}) == []


def test_activity_types_aus_dict_und_liste():
    raw = {"items": [{"typeId": 1, "typeKey": "running", "parentTypeId": 17}, {"typeKey": ""}, "quatsch"]}
    assert normalize.normalize_activity_types(raw) == [{"typeId": 1, "typeKey": "running", "parentTypeId": 17}]
    assert normalize.normalize_activity_types([{"typeId": 2, "typeKey": "cycling"}]) == [
        {"typeId": 2, "typeKey": "cycling", "parentTypeId": None}]


def test_weights_gramm_und_kilo():
    data = {"dateWeightList": [
        {"calendarDate": "2026-12-01", "weight": 80500, "bodyFat": 21.0, "bmi": 24.2, "sourceType": "INDEX_SCALE"},
        {"calendarDate": "2026-12-02", "weight": 80.5},
        {"calendarDate": "2026-12-03", "weight": 0},
        {"calendarDate": "", "weight": 80000},
    ]}
    assert normalize.normalize_weights(data) == [
        {"date": "2026-12-01", "kg": 80.5, "bodyFat": 21.0, "bmi": 24.2, "source": "INDEX_SCALE"},
        {"date": "2026-12-02", "kg": 80.5, "bodyFat": None, "bmi": None, "source": None},
    ]


def test_weights_liste_mit_zeitstempel():
    data = [{"date": 1764547200000, "weightInKg": 79.3}]
    rows = normalize.normalize_weights(data)
    assert rows and rows[0]["kg"] == 79.3 and rows[0]["date"].startswith("2025-12-")


def test_weights_leer():
    assert normalize.normalize_weights(None) == []
    assert normalize.normalize_weights({}) == []
