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


def test_weights_personal_api_daily_summaries():
    # Echte Antwort der Garmin Personal API (/weight-service/weight/range/...)
    data = {
        "dailyWeightSummaries": [
            {"summaryDate": "2026-05-29", "numOfWeightEntries": 1, "minWeight": 76980.0, "maxWeight": 76980.0,
             "latestWeight": {"date": 1780034544000, "calendarDate": "2026-05-29", "weight": 76980.0,
                              "bodyFat": 3.0, "bmi": 23.2},
             "allWeightMetrics": [{"date": 1780034544000, "calendarDate": "2026-05-29", "weight": 76980.0,
                                   "bodyFat": 3.0, "bmi": 23.2, "sourceType": "INDEX_SCALE"}]},
            {"summaryDate": "2026-05-16", "numOfWeightEntries": 2,
             "latestWeight": {"calendarDate": "2026-05-16", "weight": 77230.0},
             "allWeightMetrics": [
                 {"calendarDate": "2026-05-16", "weight": 77230.0, "bodyFat": 3.0},
                 {"calendarDate": "2026-05-16", "weight": 77300.0}]},
            {"summaryDate": "2026-05-14", "numOfWeightEntries": 1,
             "latestWeight": {"calendarDate": "2026-05-14", "weight": 77339.0},
             "allWeightMetrics": []},
            {"summaryDate": "2026-05-20", "numOfWeightEntries": 0, "latestWeight": None, "allWeightMetrics": []},
        ],
        "totalAverage": {"weight": 76724.0},
        "previousDateWeight": {"calendarDate": "2026-04-30", "weight": 77339.0},
        "nextDateWeight": None,
    }
    rows = normalize.normalize_weights(data)
    assert [(r["date"], r["kg"]) for r in rows] == [
        ("2026-05-14", 77.34),
        ("2026-05-16", 77.23),
        ("2026-05-16", 77.3),
        ("2026-05-29", 76.98),
    ]
    assert rows[3]["bodyFat"] == 3.0 and rows[3]["source"] == "INDEX_SCALE"
    assert normalize.normalize_weights({"dailyWeightSummaries": []}) == []


def test_weights_leer():
    assert normalize.normalize_weights(None) == []
    assert normalize.normalize_weights({}) == []
