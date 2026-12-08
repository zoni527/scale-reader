"""Writes grafana/dashboards/weight.json, the Weight dashboard.

Edit this file instead of the JSON, then: python3 grafana/make_dashboard.py grafana/dashboards/weight.json
and ./deploy.sh. Colours: blue/orange series and the reserved warning yellow, checked for
colour-blind safety on Grafana's dark background.
"""

import json
import sys

DS = {"type": "grafana-postgresql-datasource", "uid": "weight-pg"}
BLUE, ORANGE, WARNING = "#338ced", "#e76624", "#fbb315"
WEIGHT = "coalesce(corrected_kg, weight_kg)"


def target(ref, sql, fmt="table"):
    return {"refId": ref, "datasource": DS, "editorMode": "code", "format": fmt,
            "rawQuery": True, "rawSql": " ".join(sql.split())}


def fixed(color):
    return {"mode": "fixed", "fixedColor": color}


def override(name, props):
    return {"matcher": {"id": "byName", "options": name},
            "properties": [{"id": k, "value": v} for k, v in props.items()]}


def stat(pid, title, desc, sql, x, unit="masskg", decimals=1, color=BLUE, no_value=None):
    return {
        "id": pid, "type": "stat", "title": title, "description": desc, "datasource": DS,
        "gridPos": {"h": 4, "w": 6, "x": x, "y": 0},
        "targets": [target("A", sql)],
        "options": {"reduceOptions": {"calcs": ["lastNotNull"], "fields": "", "values": False},
                    "colorMode": "none", "graphMode": "none", "textMode": "value",
                    "justifyMode": "center", "showPercentChange": False},
        "fieldConfig": {"defaults": {"unit": unit, "decimals": decimals, "color": fixed(color),
                                     **({"noValue": no_value} if no_value else {})},
                        "overrides": []},
    }


panels = [
    stat(1, "Latest reading", "Newest accepted reading (a corrected value wins over the model's)",
         f"select taken_at as time, {WEIGHT} as weight from readings"
         " where status = 'accepted' order by taken_at desc limit 1", 0),
    stat(2, "7-day average", "Average of accepted readings from the 7 days before the newest one",
         f"select avg({WEIGHT}) as weight from readings where status = 'accepted'"
         " and taken_at > (select max(taken_at) from readings where status = 'accepted') - interval '7 days'", 6),
    stat(3, "Change in 7-day average, 4 weeks",
         "7-day average now minus the 7-day average 4 weeks earlier. Empty until there are 5 weeks of data",
         f"""with latest as (select max(taken_at) as t from readings where status = 'accepted'),
         now_avg as (select avg({WEIGHT}) as w from readings, latest where status = 'accepted'
                     and taken_at > latest.t - interval '7 days'),
         then_avg as (select avg({WEIGHT}) as w from readings, latest where status = 'accepted'
                      and taken_at <= latest.t - interval '28 days'
                      and taken_at > latest.t - interval '35 days')
         select now_avg.w - then_avg.w as change from now_avg, then_avg""", 12,
         no_value="Needs 5 weeks of data"),
    {
        "id": 4, "type": "stat", "title": "Waiting for a look",
        "description": "Doubtful readings: shown in the table below and still on the Immich timeline",
        "datasource": DS, "gridPos": {"h": 4, "w": 6, "x": 18, "y": 0},
        "targets": [target("A", "select count(*) as doubtful from readings where status = 'doubtful'")],
        "options": {"reduceOptions": {"calcs": ["lastNotNull"], "fields": "", "values": False},
                    "colorMode": "none", "graphMode": "none", "textMode": "value",
                    "justifyMode": "center", "showPercentChange": False},
        "fieldConfig": {"defaults": {"unit": "none", "decimals": 0, "color": fixed(WARNING),
                                     "links": [{"title": "Open the review page",
                                                "url": "${review_url}/", "targetBlank": True}]},
                        "overrides": []},
    },
    {
        "id": 5, "type": "timeseries", "title": "Weight",
        "description": "Dots: accepted readings. Line: average of the 7 days up to each reading."
                       " Yellow: doubtful readings, not part of the line until accepted",
        "datasource": DS, "gridPos": {"h": 13, "w": 24, "x": 0, "y": 4},
        "targets": [
            target("A", f"select taken_at as time, {WEIGHT} as \"Reading\" from readings"
                        " where status = 'accepted' and $__timeFilter(taken_at) order by 1"),
            # Averaged over all data first, then cut to the time range, so the line
            # is right from the first day shown, not only after 7 days of the range
            target("B", f"""select time, "7-day average" from (
                select taken_at as time, avg({WEIGHT}) over (order by taken_at
                    range between interval '7 days' preceding and current row) as "7-day average"
                from readings where status = 'accepted') t
                where $__timeFilter(time) order by 1"""),
            target("C", "select taken_at as time, weight_kg as \"Doubtful\" from readings"
                        " where status = 'doubtful' and weight_kg is not null"
                        " and $__timeFilter(taken_at) order by 1"),
        ],
        "options": {"legend": {"showLegend": True, "displayMode": "list", "placement": "bottom"},
                    "tooltip": {"mode": "multi", "sort": "none"}},
        "fieldConfig": {
            "defaults": {
                "unit": "masskg", "decimals": 1,
                "custom": {"drawStyle": "points", "pointSize": 8, "lineWidth": 2,
                           "showPoints": "always", "spanNulls": True, "fillOpacity": 0,
                           "axisLabel": "", "axisSoftMin": None,
                           "gradientMode": "none"},
                "color": fixed(BLUE),
            },
            "overrides": [
                override("Reading", {"color": fixed(BLUE)}),
                override("7-day average", {"color": fixed(ORANGE), "custom.drawStyle": "line",
                                           "custom.showPoints": "never", "custom.lineWidth": 2,
                                           "custom.lineInterpolation": "smooth"}),
                override("Doubtful", {"color": fixed(WARNING), "custom.pointSize": 9}),
            ],
        },
    },
    {
        "id": 6, "type": "table", "title": "Needs a look",
        "description": "Doubtful readings, newest first. Review opens the reading with its photo, to accept, correct or reject it",
        "datasource": DS, "gridPos": {"h": 9, "w": 24, "x": 0, "y": 17},
        "targets": [target("A", """select taken_at as "Taken", weight_kg as "Read (kg)",
            reason as "Why", '${review_url}/r/' || asset_id as "Review"
            from readings where status = 'doubtful' order by taken_at desc""")],
        "options": {"showHeader": True, "cellHeight": "sm"},
        "fieldConfig": {
            "defaults": {"custom": {"align": "auto", "cellOptions": {"type": "auto"}}},
            "overrides": [
                override("Taken", {"custom.width": 190}),
                override("Read (kg)", {"decimals": 1, "custom.width": 100, "noValue": "unreadable"}),
                override("Review", {"custom.width": 140, "links": [
                    {"title": "Review this reading", "url": "${__value.raw}", "targetBlank": True}],
                    "mappings": [{"type": "regex", "options": {
                        "pattern": ".*", "result": {"text": "Review"}}}]}),
            ],
        },
    },
]

# The review page's address, for the dashboard's links. deploy.sh passes it from .env
REVIEW_URL = sys.argv[2] if len(sys.argv) > 2 else "https://server.example.ts.net:8080"

dashboard = {
    "uid": "weight", "title": "Weight", "tags": ["weight"], "timezone": "browser",
    "editable": False, "schemaVersion": 41, "version": 1, "refresh": "",
    "time": {"from": "now-30d", "to": "now"},
    "templating": {"list": [{
        "name": "review_url", "type": "constant", "hide": 2,
        "label": "Review page address",
        "query": REVIEW_URL,
    }]},
    "annotations": {"list": []},
    "panels": panels,
}
json.dump(dashboard, open(sys.argv[1], "w"), indent=2)
print("written", sys.argv[1])
