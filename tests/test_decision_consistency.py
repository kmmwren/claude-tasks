"""decision_consistency: nouns, citations, matching over a corpus of open documents, and the retro CLI."""

import pathlib

import decision_consistency as dc
import pytest

ENTITY = "2026-12-07-entity-chain-deploys-snowflake-native.md"
ENTITY_TEXT = (
    "# Entity chain is Snowflake-native\n\n**Decision:** no runner.\n\n"
    "**Nouns:** `refresh-entity-chain`, `ECS task`\n"
)
RECORD = "D-069-connector-dataset-columns-are-best-guesses.md"
RECORD_TEXT = (
    "# D-069 columns are best guesses\n\n| | |\n|---|---|\n| Status | Current |\n"
    "| Nouns | `datasrc_event_id`, `ds_<vendor>_<type>` |\n\n## Decision\n\nSee `meta.common_model` and `ID`.\n"
)


def write(path: pathlib.Path, text: str) -> pathlib.Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


def test_separators_and_case_are_one_separator():
    assert dc.Phrase("entity chain").in_text("Runs the Refresh-Entity-Chain job")
    assert dc.Phrase("datasrc_event_id").in_text("column DATASRC EVENT ID exists")
    assert not dc.Phrase("entity chain").in_text("the entitychain")
    assert not dc.Phrase("event id").in_text("prevent idle")


def test_nouns_come_from_the_line_the_table_row_and_the_backtick_floor():
    entity = dc.Decision.from_text(ENTITY, ENTITY_TEXT + "\nAlso `scripts/ship.sh` and `ID`.\n")
    assert entity.declared
    assert entity.nouns == ("refresh-entity-chain", "ECS task", "scripts/ship.sh")
    assert dc.split_declared("sqlite file, state.db") == ("sqlite file", "state.db")
    record = dc.Decision.from_text(RECORD, RECORD_TEXT)
    assert record.declared and "datasrc_event_id" in record.nouns
    assert "meta.common_model" in record.nouns and "ID" not in record.nouns
    assert dc.floor_nouns("`ds_<vendor>_<type>` `x` `real_name`") == ("real_name",)


def test_a_decision_without_a_nouns_line_is_undeclared_but_keeps_the_floor():
    decision = dc.Decision.from_text(ENTITY, "**Decision:** use `refresh-entity-chain` weekly\n")
    assert not decision.declared and decision.nouns == ("refresh-entity-chain",)


def test_override_nouns_stand_in_for_the_files_own():
    decision = dc.Decision.from_text(ENTITY, ENTITY_TEXT, override=["entity-chain", "entity chain"])
    assert decision.declared and decision.nouns == ("entity-chain",)


def test_citations_are_stem_slug_and_record_id():
    record = dc.Decision.from_text(RECORD, RECORD_TEXT)
    assert record.record_id == "D-069" and record.cite == "D-069"
    assert record.cited_in("Consistent with D-069: column unchanged")
    assert record.cited_in("see connector-dataset-columns-are-best-guesses")
    assert not record.cited_in("see D-0691 and D-06")
    entity = dc.Decision.from_text(ENTITY, ENTITY_TEXT)
    assert entity.cite == ENTITY[:-3] and entity.cited_in(f"per {ENTITY[:-3]}")


def test_binding_decisions_are_the_declared_unsuperseded_ones_by_name(tmp_path):
    write(tmp_path / ENTITY, ENTITY_TEXT)
    write(tmp_path / RECORD, RECORD_TEXT)
    write(tmp_path / "2026-01-01-no-nouns.md", "**Decision:** use `refresh-entity-chain`\n")
    write(tmp_path / "2026-01-02-old.md", "**Superseded by:** newer.md\n" + ENTITY_TEXT)
    write(tmp_path / "2026-01-03-updated.md", ENTITY_TEXT + "\n## Update 2026-12-10: superseded\n")
    write(tmp_path / "notes.txt", ENTITY_TEXT)
    assert [d.name for d in dc.binding_decisions(tmp_path)] == [ENTITY[:-3], RECORD[:-3]]


@pytest.mark.parametrize(
    "marker",
    [
        "**Superseded by:** 2026-01-02-newer.md",
        "## Superseded",
        "## Update 2026-12-10: superseded",
        "## Superseded by D-12",
        "### Superseded (2026-12-10).",
    ],
)
def test_a_record_that_retires_itself_is_superseded(marker):
    assert dc.Decision.from_text(ENTITY, f"{ENTITY_TEXT}\n{marker}\n").superseded


@pytest.mark.parametrize(
    "marker",
    [
        "## Not superseded",
        "## What this superseded",
        "## Update 2026-12-10: no longer superseded",
        "# Superseded approaches compared",
        "```\n## Superseded\n```",
    ],
)
def test_a_record_that_only_mentions_supersession_still_binds(marker):
    assert not dc.Decision.from_text(ENTITY, f"{ENTITY_TEXT}\n{marker}\n").superseded


def test_an_unreadable_decision_is_skipped_with_a_warning(tmp_path, capsys):
    write(tmp_path / ENTITY, ENTITY_TEXT)
    (tmp_path / "2026-01-01-a-directory.md").mkdir()
    assert [d.name for d in dc.binding_decisions(tmp_path)] == [ENTITY[:-3]]
    assert "skipped unreadable" in capsys.readouterr().err


def test_queue_corpus_lists_open_briefs_only(tmp_path):
    root = tmp_path / "queue"
    for folder in ("inbox", "ready", "in-progress", "blocked", "parked", "done"):
        write(root / folder / "b.md", "x")
    other = write(tmp_path / "other" / "ready" / "o.md", "x")
    corpus = dc.queue_corpus([root, tmp_path / "other"])
    names = [d.path.relative_to(tmp_path).as_posix() for d in corpus.documents()]
    assert names == sorted(
        [f"queue/{f}/b.md" for f in dc.OPEN_FOLDERS] + [other.relative_to(tmp_path).as_posix()]
    )


def test_queue_corpus_skips_a_brief_it_cannot_read(tmp_path, monkeypatch):
    kept = write(tmp_path / "ready" / "kept.md", "x")
    write(tmp_path / "ready" / "gone.md", "x")
    original = pathlib.Path.read_text

    def read_text(self, *args, **kwargs):
        if self.name == "gone.md":
            raise PermissionError(self.name)
        return original(self, *args, **kwargs)

    monkeypatch.setattr(pathlib.Path, "read_text", read_text)
    assert [d.path for d in dc.queue_corpus([tmp_path]).documents()] == [kept]


def test_findings_name_uncited_documents_with_the_first_line(tmp_path):
    decision = dc.Decision.from_text(RECORD, RECORD_TEXT)
    stale = write(
        tmp_path / "ready" / "stale.md",
        "# Brief\n\nok\nCriterion: column datasrc_event_id exists\nfrom meta.common_model\n",
    )
    write(
        tmp_path / "ready" / "marked.md",
        "Consistent with D-069: no column used\nuses datasrc_event_id\n",
    )
    write(tmp_path / "ready" / "unrelated.md", "nothing here")
    found = dc.findings_for(decision, dc.queue_corpus([tmp_path]))
    assert found == [
        dc.Finding(stale, "datasrc_event_id", 4),
        dc.Finding(stale, "meta.common_model", 5),
    ]


def test_a_document_cited_only_upstream_or_retired_is_consistent(tmp_path):
    decision = dc.Decision.from_text(RECORD, RECORD_TEXT)
    uncited = "uses datasrc_event_id from meta.common_model\n"
    docs = [
        dc.Document(tmp_path / "a.md", uncited, upstream="Consistent with D-069: fine\n" + uncited),
        dc.Document(tmp_path / "b.md", uncited, retired=True),
        dc.Document(tmp_path / "c.md", uncited, upstream=uncited),
    ]
    assert {f.path.name for f in dc.findings_for(decision, dc.Corpus(docs))} == {"c.md"}


def test_a_noun_in_too_many_documents_is_broad():
    found = [
        dc.Finding(pathlib.Path(f"{i}.md"), "ECS task", 1)
        for i in range(dc.MAX_DOCUMENTS_PER_NOUN + 1)
    ]
    found.append(dc.Finding(pathlib.Path("x.md"), "refresh-entity-chain", 1))
    assert dc.broad_nouns(found) == {"ECS task": dc.MAX_DOCUMENTS_PER_NOUN + 1}


def test_render_groups_a_documents_nouns_on_its_first_line():
    path = pathlib.Path("ready/b.md")
    out = dc.render([dc.Finding(path, "one", 3), dc.Finding(path, "two", 5)])
    assert out == "  ready/b.md:3 names `one`, `two`"


BOTH_NOUNS = "Add a refresh-entity-chain job to the ECS task.\n"


def dated(path: pathlib.Path, body: str, updated: str = "") -> dc.Document:
    head = f"---\nid: {path.stem}\nupdated: {updated}\n---\n" if updated else ""
    return dc.Document(path, head + body)


def test_a_document_naming_one_noun_is_not_a_finding():
    decision = dc.Decision.from_text(ENTITY, ENTITY_TEXT)
    one = dated(pathlib.Path("one.md"), "the refresh-entity-chain job\n", "2026-12-01")
    assert dc.findings_for(decision, dc.Corpus([one])) == []


@pytest.mark.parametrize("updated", ["2026-12-06", "2026-12-07", "2026-12-09", ""])
def test_a_two_noun_document_is_flagged_however_recently_it_changed(updated):
    decision = dc.Decision.from_text(ENTITY, ENTITY_TEXT)
    doc = dated(pathlib.Path("b.md"), BOTH_NOUNS, updated)
    assert [f.noun for f in dc.findings_for(decision, dc.Corpus([doc]))] == [
        "refresh-entity-chain",
        "ECS task",
    ]


def test_a_document_changed_after_the_decision_is_cleared_only_by_citing_it():
    decision = dc.Decision.from_text(ENTITY, ENTITY_TEXT)
    cited = dated(
        pathlib.Path("cited.md"),
        f"Consistent with {decision.name}: no runner\n" + BOTH_NOUNS,
        "2026-12-09",
    )
    assert dc.findings_for(decision, dc.Corpus([cited])) == []


def test_a_one_noun_decision_needs_only_its_one_noun():
    decision = dc.Decision.from_text("2026-12-07-x.md", "**Nouns:** `refresh-entity-chain`\n")
    doc = dated(pathlib.Path("b.md"), "the refresh-entity-chain job\n")
    assert decision.nouns_required == 1
    assert len(dc.findings_for(decision, dc.Corpus([doc]))) == 1


def test_a_broad_noun_never_makes_up_a_documents_count():
    decision = dc.Decision.from_text(ENTITY, ENTITY_TEXT)
    crowd = [dated(pathlib.Path(f"c{i}.md"), "the ECS task\n") for i in range(26)]
    both = dated(pathlib.Path("both.md"), BOTH_NOUNS)
    assert dc.findings_for(decision, dc.Corpus([*crowd, both])) == []
    assert dc.broad_nouns(dc.matches(decision, dc.Corpus([*crowd, both]))) == {"ECS task": 27}


@pytest.fixture
def queue(tmp_path):
    return tmp_path / "proj" / ".tasks"


def test_cli_lists_findings_and_exits_nonzero(queue, tmp_path, capsys):
    decision = write(tmp_path / ENTITY, ENTITY_TEXT)
    stale = write(
        queue / "inbox" / "stale.md", "Run the refresh entity chain job in the ECS task\n"
    )
    assert dc.main([str(decision), "--roots", str(queue)]) == 1
    out = capsys.readouterr().out
    assert f"{stale}:1 names `refresh-entity-chain`, `ECS task`" in out and "(declared)" in out


def test_cli_with_nouns_standing_in_and_no_finding_exits_zero(queue, tmp_path, capsys):
    decision = write(tmp_path / ENTITY, ENTITY_TEXT)
    write(queue / "inbox" / "stale.md", "Run the refresh entity chain job\n")
    assert dc.main([str(decision), "--nouns", "unrelated phrase", "--roots", str(queue)]) == 0
    assert "no open brief names them" in capsys.readouterr().out


def test_cli_says_when_a_decision_has_only_the_floor(queue, tmp_path, capsys):
    decision = write(tmp_path / ENTITY, "**Decision:** use `refresh-entity-chain`\n")
    assert dc.main([str(decision), "--roots", str(queue)]) == 0
    assert "floor only, no Nouns line" in capsys.readouterr().out
