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
    for cid, res in (("a", {"game_id": "G1", "side": "away", "tier": "strong", "home_win_prob": 0.4,
                          "price_american": 150}),
                     ("b", {"fair_probs": [0.45, 0.55]}),
                     ("c", {"docs": [{"doc_id": "inj:2024:05:LV", "game_id": "G1"}]})):
        log.tool_started(cid, "t", {})
        log.tool_finished(run_id, cid, [{"type": "text", "text": str(res).replace("'", '"')}])
    draft = DraftAnswer(summary="s", picks=[DraftPick(
        game_id="G1", market="moneyline", side="away", price_american=150, estimate_p=0.6, fair_p=0.45,
        tier="strong", reasoning="r", context_doc_ids=["inj:2024:05:LV", "inj:1999:01:ZZZ"])])
    picks, rejected = build_picks(draft, run_id, db)
    assert not rejected and picks[0].context_doc_ids == ["inj:2024:05:LV"]  # invented id dropped


# ---------------------------------------------------------------- news

RSS = """<?xml version="1.0"?><rss version="2.0"><channel>
<item><title>Eagles lose DeVonta Smith for Sunday</title><link>https://x.test/1</link>
<description>&lt;p&gt;Philadelphia WR is out with a hamstring.&lt;/p&gt;</description>
<pubDate>Fri, 04 Oct 2024 15:00:00 GMT</pubDate></item>
<item><title>UNC nearly upsets No. 1 Miami</title><link>https://x.test/2</link>
<description>College football recap.</description><pubDate>Sat, 05 Oct 2024 02:00:00 GMT</pubDate></item>
<item><title>Raiders and Broncos prepare for Sunday</title><link>https://x.test/3</link>
<description>Preview.</description><pubDate>Fri, 04 Oct 2024 12:00:00 -0400</pubDate></item>
<item><title>No date on this one</title><link>https://x.test/4</link></item>
</channel></rss>"""


def test_parse_feed_cleans_html_normalises_to_utc_and_skips_undated():
    from data.news import parse_feed

    items = parse_feed(RSS, "espn")
    assert [i["link"] for i in items] == ["https://x.test/1", "https://x.test/2", "https://x.test/3"]
    assert items[0]["summary"] == "Philadelphia WR is out with a hamstring."
    assert items[0]["published"] == datetime(2024, 10, 4, 15, 0)
    assert items[2]["published"] == datetime(2024, 10, 4, 16, 0)  # -0400 converted to UTC


def test_team_tagging_ignores_bare_city_names():
    from data.news import teams_in

    assert teams_in("Raiders and Broncos prepare") == ["LV", "DEN"]
    assert teams_in("UNC nearly upsets No. 1 Miami") == []  # a college story, not the Dolphins
    assert teams_in("Packers visit Kansas City") == ["GB", "KC"]


def _news_games():
    return pd.DataFrame([
        dict(game_id="2024_05_DEN_LV", kickoff=pd.Timestamp("2024-10-06 20:05"), home_team="LV", away_team="DEN"),
        dict(game_id="2024_01_LV_KC", kickoff=pd.Timestamp("2024-09-08 17:00"), home_team="KC", away_team="LV"),
    ])


def test_news_docs_link_to_the_next_game_and_dedupe_across_feeds():
    from data.news import build_docs, parse_feed

    items = parse_feed(RSS, "espn") + parse_feed(RSS, "yahoo")  # same stories from two feeds
    docs = build_docs(items, _news_games()).set_index("doc_id")
    ids = set(docs.index)
    assert len(docs) == len(ids) == 4  # PHI story, untagged college story, LV + DEN preview (no repeats)
    lv = docs[docs.team == "LV"].iloc[0]
    assert lv.game_id == "2024_05_DEN_LV" and lv.kind == "news" and lv.source_url == "https://x.test/3"
    assert lv.body.startswith("[espn]")  # first feed wins
    assert docs[docs.team.isna()].iloc[0].title == "UNC nearly upsets No. 1 Miami"


def test_news_load_only_adds_new_stories_and_never_deletes():
    from data.news import build_docs, load, parse_feed

    conn = _db()
    docs = build_docs(parse_feed(RSS, "espn"), _news_games())
    first = load(conn, docs)
    assert first == len(docs) and load(conn, docs) == 0
    before = conn.execute("SELECT count(*) FROM rag_docs").fetchone()[0]
    load(conn, docs.iloc[:0])
    assert conn.execute("SELECT count(*) FROM rag_docs").fetchone()[0] == before


def test_game_context_includes_recent_news_before_kickoff():
    from data.news import build_docs, load, parse_feed

    conn = _db()
    load(conn, build_docs(parse_feed(RSS, "espn"), _news_games()))
    conn.execute("UPDATE rag_docs SET game_id = '2024_05_DEN_LV' WHERE kind = 'news' AND team IN ('LV', 'DEN')")
    r = ctx.get_game_context(Database(conn=conn), GetGameContextRequest(game_id="2024_05_DEN_LV"))
    kinds = sorted(d.kind for d in r.docs)
    assert kinds.count("news") == 2 and kinds.count("injury") == 2
    early = ctx.get_game_context(Database(conn=conn), GetGameContextRequest(
        game_id="2024_05_DEN_LV", as_of=datetime(2024, 10, 4, 13, 0)))
    assert "news" not in {d.kind for d in early.docs}  # stories published after as_of are hidden


def test_feed_fetch_retries_a_bad_answer_then_succeeds(monkeypatch, capsys):
    from data import news as nw

    rss = ("<rss><channel><item><title>Texans beat Colts</title><link>http://x/1</link>"
           "<description>d</description><pubDate>Thu, 19 Nov 2026 12:00:00 GMT</pubDate></item></channel></rss>")
    answers = iter(["<html><br></html>", "", rss])

    class Resp:
        status_code = 200
        headers = {"content-type": "text/xml"}  # noqa: RUF012

        def __init__(self, text):
            self.text = text

        def raise_for_status(self):
            pass

    monkeypatch.setattr(nw.httpx, "get", lambda *a, **k: Resp(next(answers)))
    monkeypatch.setattr(nw, "RETRY_WAIT_S", 0)
    assert len(nw.fetch({"espn": "http://x"})) == 1

    monkeypatch.setattr(nw.httpx, "get", lambda *a, **k: Resp("<html><br></html>"))
    assert nw.fetch({"espn": "http://x"}) == []
    out = capsys.readouterr().out
    assert "espn: HTTP 200" in out and "skipped (ParseError)" in out
