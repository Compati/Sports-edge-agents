from datetime import datetime

import pandas as pd
import pytest

from agents.decision_log import DecisionLog
from agents.picks import DraftAnswer, DraftPick, build_picks
from contracts.tools import GetGameContextRequest, SearchContextRequest
from data.db import connect, init_schema
from data.injuries import build_docs, load
from mcp_servers import context as ctx
from mcp_servers.common import Database


def _games():
    return pd.DataFrame([
        dict(game_id="2024_05_DEN_LV", season=2024, week=5, kickoff=pd.Timestamp("2024-10-06 20:05"),
             home_team="LV", away_team="DEN"),
        dict(game_id="2024_06_LV_KC", season=2024, week=6, kickoff=pd.Timestamp("2024-10-13 20:05"),
             home_team="KC", away_team="LV"),
    ])


def _inj():
    def row(team, week, name, pos, status, injury, stamp):
        return dict(season=2024, week=week, team=team, full_name=name, position=pos,
                    report_status=status, report_primary_injury=injury, report_secondary_injury=None,
                    date_modified=stamp)

    return pd.DataFrame([
        row("LV", 5, "Gardner Minshew", "QB", "Out", "Knee", pd.Timestamp("2024-10-04 20:00", tz="UTC")),
        row("LV", 5, "Davante Adams", "WR", "Questionable", "Hamstring", pd.Timestamp("2024-10-04 20:30", tz="UTC")),
        row("DEN", 5, "Bo Nix", "QB", "Questionable", "Ankle", pd.Timestamp("2024-10-05 21:00", tz="UTC")),
        row("DEN", 5, "Healthy Guy", "TE", None, None, pd.Timestamp("2024-10-05 21:00", tz="UTC")),
        row("LV", 6, "Gardner Minshew", "QB", "Doubtful", "Knee", pd.Timestamp("2099-01-01", tz="UTC")),
        row("ZZZ", 6, "Nobody", "K", "Out", "Hip", pd.Timestamp("2024-10-12", tz="UTC")),  # no game
    ])


def test_build_docs_groups_by_team_week_and_flags_qb():
    docs = build_docs(_inj(), _games()).set_index("doc_id")
    assert set(docs.index) == {"inj:2024:05:LV", "inj:2024:05:DEN", "inj:2024:06:LV"}
    lv = docs.loc["inj:2024:05:LV"]
    assert lv.game_id == "2024_05_DEN_LV" and "QB OUT: Gardner Minshew" in lv.title
    assert "OUT: Gardner Minshew (QB, Knee)" in lv.body and "QUESTIONABLE: Davante Adams" in lv.body
    assert "Healthy Guy" not in docs.loc["inj:2024:05:DEN"].body  # no report_status: not listed
    assert lv.published_at == pd.Timestamp("2024-10-04 20:30")  # newest modification time


def test_published_at_is_capped_at_kickoff_and_approximated_without_timestamps():
    docs = build_docs(_inj(), _games()).set_index("doc_id")
    assert docs.loc["inj:2024:06:LV"].published_at == pd.Timestamp("2024-10-13 20:05")  # future stamp capped
    nostamp = _inj().drop(columns="date_modified")
    d = build_docs(nostamp, _games()).set_index("doc_id").loc["inj:2024:05:LV"]
    assert d.published_at == pd.Timestamp("2024-10-06 20:05") - pd.Timedelta(hours=26)
    assert "approximate" in d.body


def _db():
    conn = connect(":memory:")
    init_schema(conn)
    for g in _games().itertuples():
        conn.execute("INSERT INTO games (game_id, season, week, kickoff, home_team, away_team)"
                     " VALUES (?,?,?,?,?,?)", [g.game_id, g.season, g.week, g.kickoff, g.home_team, g.away_team])
    assert load(conn, _inj()) == 3
    assert load(conn, _inj()) == 3  # idempotent
    assert conn.execute("SELECT count(*) FROM rag_docs").fetchone()[0] == 3
    return conn


def test_load_spares_synthetic_docs():
    conn = _db()
    conn.execute("INSERT INTO rag_docs (doc_id, kind, body, is_synthetic) VALUES ('syn1','news','x',TRUE)")
    load(conn, _inj())
    assert conn.execute("SELECT count(*) FROM rag_docs WHERE is_synthetic").fetchone()[0] == 1


def test_game_context_is_point_in_time_and_per_game():
    db = Database(conn=_db())
    r = ctx.get_game_context(db, GetGameContextRequest(game_id="2024_05_DEN_LV"))
    assert {d.doc_id for d in r.docs} == {"inj:2024:05:LV", "inj:2024:05:DEN"} and not r.missing_teams
    early = ctx.get_game_context(db, GetGameContextRequest(
        game_id="2024_05_DEN_LV", as_of=datetime(2024, 10, 4, 21, 0)))
    assert [d.doc_id for d in early.docs] == ["inj:2024:05:LV"] and early.missing_teams == ["DEN"]
    # The week-6 LV report is not shown for the week-5 game, and week 5 is not shown for week 6.
    wk6 = ctx.get_game_context(db, GetGameContextRequest(game_id="2024_06_LV_KC"))
    assert [d.doc_id for d in wk6.docs] == ["inj:2024:06:LV"] and wk6.missing_teams == ["KC"]


def test_search_filters_and_ranks():
    db = Database(conn=_db())
    r = ctx.search_context(db, SearchContextRequest(query="ankle quarterback"))
    assert r.docs[0].doc_id == "inj:2024:05:DEN" and r.docs[0].score > 0
    none_yet = ctx.search_context(db, SearchContextRequest(team="LV", as_of=datetime(2024, 1, 1)))
    assert none_yet.docs == []  # nothing published before the cutoff
    newest = ctx.search_context(db, SearchContextRequest(team="LV", limit=1))
    assert newest.docs[0].doc_id == "inj:2024:06:LV"  # no query: newest first
    assert ctx.search_context(db, SearchContextRequest(query="zzzz qqqq")).docs  # no match: still returns


def test_unknown_game_is_an_error():
    with pytest.raises(ValueError):
        ctx.get_game_context(Database(conn=_db()), GetGameContextRequest(game_id="nope"))


def test_picks_only_cite_documents_the_run_actually_retrieved(tmp_path):
    db = str(tmp_path / "c.duckdb")
    log = DecisionLog(db)
    run_id = log.start_run("q")
    for cid, res in (("a", {"game_id": "G1", "home_win_prob": 0.4, "price_american": 150}),
                     ("b", {"fair_probs": [0.45, 0.55]}),
                     ("c", {"docs": [{"doc_id": "inj:2024:05:LV", "game_id": "G1"}]})):
        log.tool_started(cid, "t", {})
        log.tool_finished(run_id, cid, [{"type": "text", "text": str(res).replace("'", '"')}])
    draft = DraftAnswer(summary="s", picks=[DraftPick(
        game_id="G1", market="moneyline", side="away", price_american=150, model_p=0.6, fair_p=0.45,
        reasoning="r", context_doc_ids=["inj:2024:05:LV", "inj:1999:01:ZZZ"])])
    picks, rejected = build_picks(draft, run_id, db)
    assert not rejected and picks[0].context_doc_ids == ["inj:2024:05:LV"]  # invented id dropped
