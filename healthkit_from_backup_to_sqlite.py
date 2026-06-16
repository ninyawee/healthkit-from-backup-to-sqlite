#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11"
# dependencies = []
# ///
"""
healthkit-from-backup-to-sqlite — Dogsheep-style importer for the *raw* HealthKit
store pulled from an iPhone backup (NOT the Health app's export.xml).

Reads the raw `healthdb_secure.sqlite` (the iCloud master / source of truth,
opened read-only + immutable) and builds a derived, disposable `health.db`
lens: readable type names, ISO-8601 timestamps, human units, and daily
rollups. Delete health.db and re-run any time — nothing here is authoritative.
Explore it with `datasette health.db`.

Two raw quirks handled:
  - timestamps are Apple-absolute seconds (since 2001-01-01) -> +978307200 = Unix
  - data_type is an integer enum with no in-DB string table (mapped below,
    cross-checked against christophhagen/HealthDB and the DB's own row counts)

Usage:
  ./healthkit_from_backup_to_sqlite.py [RAW_SECURE_DB] [OUT_DB] [TZ_OFFSET_HOURS]
Defaults: ./healthdb_secure.sqlite  ./health.db  +0 (UTC for daily rollups)
Set TZ_OFFSET_HOURS to your timezone (e.g. 7 for UTC+7) so daily rollups land on
local calendar days. (HealthKit has no single fixed timezone; samples carry their
own `tz`, but the daily-rollup views need one offset to bucket by.)
"""
import sqlite3
import sys
from pathlib import Path

APPLE_EPOCH_OFFSET = 978307200  # seconds between 2001-01-01 and 1970-01-01

RAW = Path(sys.argv[1]) if len(sys.argv) > 1 else Path("healthdb_secure.sqlite")
OUT = Path(sys.argv[2]) if len(sys.argv) > 2 else Path("health.db")
_TZ = float(sys.argv[3]) if len(sys.argv) > 3 else 0.0
LOCAL_TZ_MODIFIER = f"{_TZ:+g} hours"  # daily rollups bucket by this local-day offset

# data_type enum -> (short_name, kind, canonical_unit_when_original_is_null)
# canonical_unit only matters for types Apple stores without an original unit
# (steps/distance/energy/flights); everything else resolves via unit_strings.
QUANTITY = {
    0: ("BodyMassIndex", "count"), 1: ("BodyFatPercentage", "%"), 2: ("Height", "m"),
    3: ("BodyMass", "kg"), 4: ("LeanBodyMass", "kg"), 14: ("OxygenSaturation", "%"),
    15: ("BloodGlucose", None), 16: ("BloodPressureSystolic", None),
    17: ("BloodPressureDiastolic", None), 19: ("PeripheralPerfusionIndex", "%"),
    5: ("HeartRate", "count/s"), 7: ("StepCount", "count"),
    8: ("DistanceWalkingRunning", "m"), 9: ("BasalEnergyBurned", "kcal"),
    10: ("ActiveEnergyBurned", "kcal"), 12: ("FlightsClimbed", "count"),
    58: ("ElectrodermalActivity", None), 60: ("InhalerUsage", "count"),
    61: ("RespiratoryRate", "count/s"), 62: ("BodyTemperature", None),
    71: ("ForcedVitalCapacity", None), 72: ("ForcedExpiratoryVolume1", None),
    73: ("PeakExpiratoryFlowRate", None), 75: ("AppleExerciseTime", "min"),
    83: ("DistanceCycling", "m"), 87: ("DietaryWater", None), 89: ("UVExposure", "count"),
    90: ("BasalBodyTemperature", None), 101: ("PushCount", "count"),
    110: ("DistanceSwimming", "m"), 111: ("SwimmingStrokeCount", "count"),
    113: ("DistanceWheelchair", "m"), 114: ("WaistCircumference", "m"),
    118: ("RestingHeartRate", "count/min"), 124: ("VO2Max", None),
    125: ("InsulinDelivery", None), 137: ("WalkingHeartRateAverage", "count/min"),
    138: ("DistanceDownhillSnowSports", "m"), 139: ("HeartRateVariabilitySDNN", "ms"),
    172: ("EnvironmentalAudioExposure", "dBASPL"), 173: ("HeadphoneAudioExposure", "dBASPL"),
    182: ("WalkingDoubleSupportPercentage", "%"), 183: ("SixMinuteWalkTestDistance", "m"),
    186: ("AppleStandTime", "s"), 187: ("WalkingSpeed", "m/s"), 188: ("WalkingStepLength", "m"),
    194: ("WalkingAsymmetryPercentage", "%"), 195: ("StairAscentSpeed", "m/s"),
    196: ("StairDescentSpeed", "m/s"), 248: ("AtrialFibrillationBurden", "%"),
    249: ("AppleWalkingSteadiness", "%"), 251: ("NumberOfAlcoholicBeverages", "count"),
    258: ("RunningStrideLength", "m"), 259: ("RunningVerticalOscillation", "cm"),
    260: ("RunningGroundContactTime", "ms"), 266: ("HeartRateRecoveryOneMinute", "count/min"),
    269: ("UnderwaterDepth", "m"), 270: ("RunningPower", "W"), 272: ("EnvironmentalSoundReduction", "dBASPL"),
    274: ("RunningSpeed", "m/s"), 277: ("WaterTemperature", None), 279: ("TimeInDaylight", "min"),
    280: ("CyclingPower", "W"), 281: ("CyclingSpeed", "m/s"), 282: ("CyclingCadence", "count/min"),
    283: ("CyclingFunctionalThresholdPower", "W"), 286: ("PhysicalEffort", "kcal/hr·kg"),
}
CATEGORY = {
    63: "SleepAnalysis", 70: "AppleStandHour", 91: "CervicalMucusQuality",
    92: "OvulationTestResult", 95: "MenstrualFlow", 96: "IntermenstrualBleeding",
    97: "SexualActivity", 99: "MindfulSession", 147: "LowHeartRateEvent",
    178: "EnvironmentalAudioExposureEvent", 189: "ToothbrushingEvent",
    191: "Pregnancy", 192: "Lactation", 193: "Contraceptive", 206: "Fainting",
    207: "Dizziness", 237: "HandwashingEvent",
}
OTHER = {
    67: "WeeklyCalorieGoal", 76: "WorkoutActivity", 79: "Workout", 102: "WorkoutRoute",
    104: "StandHourGoal", 105: "ExerciseMinutesGoal", 116: "AppleWatchCharging",
    119: "HeartbeatSeries", 144: "ECGSample", 145: "Audiogram", 198: "SleepSchedule",
    287: "AnxietyRiskQuestionaire", 288: "DepressionRiskQuestionaire",
}
# HKWorkoutActivityType
WORKOUT = {
    1: "American Football", 2: "Archery", 3: "Australian Football", 4: "Badminton",
    5: "Baseball", 6: "Basketball", 7: "Bowling", 8: "Boxing", 9: "Climbing",
    10: "Cricket", 11: "Cross Training", 12: "Curling", 13: "Cycling", 14: "Dance",
    16: "Elliptical", 17: "Equestrian Sports", 18: "Fencing", 19: "Fishing",
    20: "Functional Strength Training", 21: "Golf", 22: "Gymnastics", 23: "Handball",
    24: "Hiking", 25: "Hockey", 26: "Hunting", 27: "Lacrosse", 28: "Martial Arts",
    29: "Mind and Body", 31: "Paddle Sports", 32: "Play", 33: "Preparation and Recovery",
    34: "Racquetball", 35: "Rowing", 36: "Rugby", 37: "Running", 38: "Sailing",
    39: "Skating Sports", 40: "Snow Sports", 41: "Soccer", 42: "Softball", 43: "Squash",
    44: "Stair Climbing", 45: "Surfing Sports", 46: "Swimming", 47: "Table Tennis",
    48: "Tennis", 49: "Track and Field", 50: "Traditional Strength Training",
    51: "Volleyball", 52: "Walking", 53: "Water Fitness", 54: "Water Polo",
    55: "Water Sports", 56: "Wrestling", 57: "Yoga", 58: "Barre", 59: "Core Training",
    60: "Cross Country Skiing", 61: "Downhill Skiing", 62: "Flexibility",
    63: "High Intensity Interval Training", 64: "Jump Rope", 65: "Kickboxing",
    66: "Pilates", 67: "Snowboarding", 68: "Stairs", 69: "Step Training",
    70: "Wheelchair Walk Pace", 71: "Wheelchair Run Pace", 72: "Tai Chi",
    73: "Mixed Cardio", 74: "Hand Cycling", 75: "Disc Sports", 76: "Fitness Gaming",
    77: "Cardio Dance", 78: "Social Dance", 79: "Pickleball", 80: "Cooldown",
    82: "Swim Bike Run", 83: "Transition", 84: "Underwater Diving", 3000: "Other",
}
# (category_short, raw_value) -> label, for the categories worth decoding
CATEGORY_VALUES = {
    ("SleepAnalysis", 0): "In Bed", ("SleepAnalysis", 1): "Asleep (unspecified)",
    ("SleepAnalysis", 2): "Awake", ("SleepAnalysis", 3): "Asleep (Core)",
    ("SleepAnalysis", 4): "Asleep (Deep)", ("SleepAnalysis", 5): "Asleep (REM)",
    ("AppleStandHour", 0): "Stood", ("AppleStandHour", 1): "Idle",
}


def main() -> None:
    if not RAW.exists():
        sys.exit(f"raw DB not found: {RAW}")
    OUT.unlink(missing_ok=True)

    con = sqlite3.connect(f"file:{OUT}?mode=rwc", uri=True)
    con.execute(f"ATTACH DATABASE 'file:{RAW}?mode=ro&immutable=1' AS raw")
    cur = con.cursor()

    # --- reference tables ---
    cur.execute("CREATE TABLE data_types (data_type INTEGER PRIMARY KEY, name TEXT, kind TEXT, canonical_unit TEXT)")
    rows = (
        [(k, v[0], "quantity", v[1]) for k, v in QUANTITY.items()]
        + [(k, v, "category", None) for k, v in CATEGORY.items()]
        + [(k, v, "other", None) for k, v in OTHER.items()]
    )
    cur.executemany("INSERT INTO data_types VALUES (?,?,?,?)", rows)

    cur.execute("CREATE TABLE workout_types (id INTEGER PRIMARY KEY, name TEXT)")
    cur.executemany("INSERT INTO workout_types VALUES (?,?)", WORKOUT.items())

    cur.execute("CREATE TABLE category_value_labels (type TEXT, value INTEGER, label TEXT, PRIMARY KEY (type, value))")
    cur.executemany("INSERT INTO category_value_labels VALUES (?,?,?)",
                    [(t, v, lbl) for (t, v), lbl in CATEGORY_VALUES.items()])

    ts = lambda col: f"datetime({col}+{APPLE_EPOCH_OFFSET},'unixepoch')"  # noqa: E731

    # --- quantity samples (the bulk) ---
    # `quantity` is each type's HK-canonical unit (differs by type: HeartRate=count/s,
    # RestingHeartRate=count/min); `original_quantity` is the same value in `original_unit`.
    # Resolve the human value (prefer original), then normalize pulse rates stored as
    # count/s -> count/min (×60); count/s only ever appears for heart/respiratory rates.
    cur.execute(f"""
        CREATE TABLE quantity_samples AS
        WITH r AS (
          SELECT s.data_id,
                 COALESCE(dt.name, 'Unknown_' || s.data_type) AS type,
                 {ts('s.start_date')} AS start_utc,
                 {ts('s.end_date')}   AS end_utc,
                 COALESCE(q.original_quantity, q.quantity) AS raw_value,
                 COALESCE(us.unit_string, dt.canonical_unit) AS raw_unit,
                 q.quantity AS canonical_value,
                 p.origin_product_type AS source,
                 p.tz_name AS tz
          FROM raw.samples s
          JOIN raw.quantity_samples q ON q.data_id = s.data_id
          LEFT JOIN raw.unit_strings us ON q.original_unit = us.ROWID
          LEFT JOIN data_types dt ON dt.data_type = s.data_type
          LEFT JOIN raw.objects o ON o.data_id = s.data_id
          LEFT JOIN raw.data_provenances p ON o.provenance = p.ROWID
          WHERE s.start_date > 0
        )
        SELECT data_id, type, start_utc, end_utc,
               CASE WHEN raw_unit='count/s' THEN raw_value*60.0 ELSE raw_value END AS value,
               CASE WHEN raw_unit='count/s' THEN 'count/min' ELSE raw_unit END AS unit,
               canonical_value, source, tz
        FROM r
    """)
    cur.execute("CREATE INDEX qs_type_start ON quantity_samples(type, start_utc)")

    # --- category samples (sleep, stand hours, mindful, symptoms...) ---
    cur.execute(f"""
        CREATE TABLE category_samples AS
        SELECT s.data_id,
               COALESCE(dt.name, 'Unknown_' || s.data_type) AS type,
               {ts('s.start_date')} AS start_utc,
               {ts('s.end_date')}   AS end_utc,
               c.value AS value,
               lbl.label AS value_label,
               p.origin_product_type AS source,
               p.tz_name AS tz
        FROM raw.samples s
        JOIN raw.category_samples c ON c.data_id = s.data_id
        LEFT JOIN data_types dt ON dt.data_type = s.data_type
        LEFT JOIN category_value_labels lbl
               ON lbl.type = dt.name AND lbl.value = c.value
        LEFT JOIN raw.objects o ON o.data_id = s.data_id
        LEFT JOIN raw.data_provenances p ON o.provenance = p.ROWID
        WHERE s.start_date > 0
    """)
    cur.execute("CREATE INDEX cs_type_start ON category_samples(type, start_utc)")

    # --- workouts (primary activity per workout) ---
    cur.execute(f"""
        CREATE TABLE workouts AS
        SELECT w.data_id,
               COALESCE(wt.name, 'Type_' || a.activity_type) AS activity,
               {ts('a.start_date')} AS start_utc,
               {ts('a.end_date')}   AS end_utc,
               round(a.duration/60.0, 1) AS duration_min,
               w.total_distance AS distance_km,
               p.origin_product_type AS source,
               p.tz_name AS tz
        FROM raw.workouts w
        LEFT JOIN raw.workout_activities a
               ON a.owner_id = w.data_id AND a.is_primary_activity = 1
        LEFT JOIN workout_types wt ON wt.id = a.activity_type
        LEFT JOIN raw.objects o ON o.data_id = w.data_id
        LEFT JOIN raw.data_provenances p ON o.provenance = p.ROWID
    """)

    # --- convenience views ---
    L = LOCAL_TZ_MODIFIER
    cur.executescript(f"""
        CREATE VIEW samples AS
            SELECT data_id, 'quantity' AS kind, type, start_utc, end_utc,
                   value, unit, source FROM quantity_samples
            UNION ALL
            SELECT data_id, 'category' AS kind, type, start_utc, end_utc,
                   value, value_label AS unit, source FROM category_samples;

        CREATE VIEW daily_steps AS
            SELECT date(start_utc,'{L}') AS day, CAST(round(sum(value)) AS INT) AS steps
            FROM quantity_samples WHERE type='StepCount' GROUP BY day ORDER BY day;

        CREATE VIEW daily_distance_km AS
            SELECT date(start_utc,'{L}') AS day, round(sum(value)/1000.0, 2) AS km
            FROM quantity_samples WHERE type='DistanceWalkingRunning' GROUP BY day ORDER BY day;

        CREATE VIEW daily_active_energy AS
            SELECT date(start_utc,'{L}') AS day, CAST(round(sum(value)) AS INT) AS kcal
            FROM quantity_samples WHERE type='ActiveEnergyBurned' GROUP BY day ORDER BY day;

        CREATE VIEW daily_heart_rate AS
            SELECT date(start_utc,'{L}') AS day,
                   CAST(round(avg(value)) AS INT) AS avg_bpm,
                   CAST(min(value) AS INT) AS min_bpm,
                   CAST(max(value) AS INT) AS max_bpm,
                   count(*) AS n
            FROM quantity_samples WHERE type='HeartRate' GROUP BY day ORDER BY day;

        CREATE VIEW daily_sleep_hours AS
            SELECT date(start_utc,'{L}') AS day,
                   round(sum((julianday(end_utc)-julianday(start_utc))*24.0), 2) AS asleep_hours
            FROM category_samples
            WHERE type='SleepAnalysis' AND value IN (1,3,4,5) GROUP BY day ORDER BY day;
    """)

    con.commit()

    # --- verification / summary ---
    def q(sql):
        return cur.execute(sql).fetchall()

    print(f"built {OUT}  ({OUT.stat().st_size/1e6:.0f} MB)")
    print("\nrow counts:")
    for t in ("quantity_samples", "category_samples", "workouts"):
        print(f"  {t:18} {q(f'SELECT count(*) FROM {t}')[0][0]:>9,}")
    print(f"\ndate range: {q('SELECT min(start_utc), max(start_utc) FROM quantity_samples')[0]}")
    print("\ntop quantity types:")
    for name, n in q("SELECT type, count(*) c FROM quantity_samples GROUP BY type ORDER BY c DESC LIMIT 8"):
        print(f"  {name:28} {n:>9,}")
    print("\nworkouts by activity:")
    for act, n, km in q("SELECT activity, count(*) c, round(avg(distance_km),2) FROM workouts GROUP BY activity ORDER BY c DESC"):
        print(f"  {act:32} {n:>4}   avg {km or 0:>5.1f} km")
    print("\nlast 5 days steps / km / kcal / avg-hr / sleep-h:")
    for r in q("""
        SELECT s.day, s.steps, d.km, e.kcal, h.avg_bpm, sl.asleep_hours
        FROM daily_steps s
        LEFT JOIN daily_distance_km d USING(day)
        LEFT JOIN daily_active_energy e USING(day)
        LEFT JOIN daily_heart_rate h USING(day)
        LEFT JOIN daily_sleep_hours sl USING(day)
        ORDER BY s.day DESC LIMIT 5"""):
        print(f"  {r[0]}  steps={r[1]:>6}  km={r[2] or 0:>5}  kcal={r[3] or 0:>4}  hr={r[4] or '-':>3}  sleep={r[5] or 0:>4}h")

    con.close()


if __name__ == "__main__":
    main()
