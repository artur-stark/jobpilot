"""Command line entry point: collect -> feed -> stats."""

from __future__ import annotations

import argparse
import json
import time
import webbrowser
from datetime import UTC, datetime

import httpx
from rich.console import Console
from rich.panel import Panel
from rich.table import Table
from sqlalchemy import or_
from sqlmodel import Session, func, select

from jobpilot import __version__, enrich, shortlist
from jobpilot.config import Settings
from jobpilot.db import SourceRun, Vacancy, VacancyCluster, init_db, make_engine, session_scope
from jobpilot.normalize.dedupe import insert_vacancy
from jobpilot.sources import build_sources

console = Console()


def _open_db(args: argparse.Namespace, settings: Settings):
    engine = make_engine(args.db or settings.db_url)
    init_db(engine)
    return engine


def cmd_collect(args: argparse.Namespace, settings: Settings) -> int:
    engine = _open_db(args, settings)
    configs = settings.load_sources(args.source)
    if not configs:
        console.print("[yellow]no enabled sources in config/sources.yml[/yellow]")
        return 1

    rows: list[tuple[str, int, int, int, int, str]] = []
    with httpx.Client(timeout=settings.http_timeout, follow_redirects=True) as client:
        for source in build_sources(configs, client, settings.user_agent):
            started = time.monotonic()
            fetched = inserted = duplicates = errors = 0
            message = ""
            try:
                raws = source.fetch()
                fetched = len(raws)
                if args.limit:
                    raws = raws[: args.limit]
                with session_scope(engine) as session:
                    for raw in raws:
                        try:
                            result = insert_vacancy(
                                session,
                                raw,
                                priority=source.priority,
                                fuzzy_threshold=settings.fuzzy_threshold,
                                fuzzy_window_days=settings.fuzzy_window_days,
                            )
                        except Exception as exc:  # noqa: BLE001 - keep the run alive
                            errors += 1
                            message = f"{type(exc).__name__}: {exc}"
                            continue
                        if result.inserted:
                            inserted += 1
                            duplicates += int(result.merged)
                        else:
                            duplicates += 1
            except Exception as exc:  # noqa: BLE001 - one broken source must not stop others
                errors += 1
                message = f"{type(exc).__name__}: {exc}"

            elapsed = time.monotonic() - started
            with session_scope(engine) as session:
                session.add(
                    SourceRun(
                        source=source.id,
                        fetched=fetched,
                        inserted=inserted,
                        duplicates=duplicates,
                        errors=errors,
                        finished_at=datetime.now(UTC),
                        message=message[:500] or None,
                    )
                )
            rows.append((source.id, fetched, inserted, duplicates, errors, f"{elapsed:.1f}s"))
            console.print(
                f"  {source.id}: fetched={fetched} new={inserted} "
                f"dup={duplicates} errors={errors} ({elapsed:.1f}s)"
            )

    table = Table(title="collect summary")
    for column in ("source", "fetched", "new", "duplicates", "errors", "time"):
        table.add_column(column)
    for row in rows:
        table.add_row(*[str(value) for value in row])
    console.print(table)
    return 0


def _dup_counts(session: Session) -> dict[int, int]:
    rows = session.exec(
        select(Vacancy.cluster_id, func.count()).group_by(Vacancy.cluster_id)
    ).all()
    return {cluster_id: count for cluster_id, count in rows if cluster_id is not None}


def _feed_item(vacancy: Vacancy, duplicates: dict[int, int]) -> dict:
    published = vacancy.published_at or vacancy.fetched_at
    return {
        "id": vacancy.id,
        "source": vacancy.source,
        "title": vacancy.title,
        "company": vacancy.company,
        "salary": vacancy.salary_label,
        "city": vacancy.city,
        "work_format": vacancy.work_format,
        "experience": vacancy.experience,
        "language": vacancy.language,
        "published_at": published.isoformat() if published else None,
        "published_label": published.strftime("%d.%m") if published else "-",
        "url": vacancy.url,
        "skills": vacancy.skill_list,
        "is_active": vacancy.is_active,
        "valid_through": vacancy.valid_through.isoformat() if vacancy.valid_through else None,
        "duplicates": duplicates.get(vacancy.cluster_id or 0, 1) - 1,
    }


def _freshness(vacancy: Vacancy) -> float:
    published = vacancy.published_at or vacancy.fetched_at
    if published.tzinfo is None:
        published = published.replace(tzinfo=UTC)
    return published.timestamp()


def cmd_feed(args: argparse.Namespace, settings: Settings) -> int:
    engine = _open_db(args, settings)
    scored = args.score or args.min_score > 0 or bool(args.persona)
    with session_scope(engine) as session:
        stmt = select(Vacancy).join(VacancyCluster, Vacancy.id == VacancyCluster.primary_id)
        if not args.show_archived:
            # is_active is NULL until a posting is enriched, so keep those too
            stmt = stmt.where(or_(Vacancy.is_active.is_(None), Vacancy.is_active.is_(True)))
        if args.remote:
            stmt = stmt.where(Vacancy.work_format == "remote")
        if args.level:
            stmt = stmt.where(Vacancy.experience.in_(args.level))
        if not scored:
            # scoring has to see every row before it can cut the list
            stmt = stmt.order_by(
                func.coalesce(Vacancy.published_at, Vacancy.fetched_at).desc()
            ).limit(args.limit)
        vacancies = list(session.exec(stmt).all())
        duplicates = _dup_counts(session)

    items: list[dict] = []
    if scored:
        try:
            ranked = shortlist.rank(vacancies, settings, persona=args.persona)
        except ValueError as exc:
            console.print(f"[red]{exc}[/red]")
            return 1
        ranked.sort(key=lambda row: (row.top.score if row.top else -1.0, _freshness(row.vacancy)))
        ranked.reverse()
        for row in ranked:
            if row.top is None or row.top.score < args.min_score:
                continue
            item = _feed_item(row.vacancy, duplicates)
            item["score"] = row.top.score
            item["persona"] = row.top.persona
            item["reasons"] = row.top.reasons
            item["gaps"] = row.top.gaps
            items.append(item)
        items = items[: args.limit]
    else:
        items = [_feed_item(vacancy, duplicates) for vacancy in vacancies]

    if args.json:
        console.print_json(json.dumps(items, ensure_ascii=False))
        return 0


    if not items:
        console.print("[yellow]feed is empty - run `jobpilot collect` first[/yellow]")
        return 1

    table = Table(title=f"jobpilot feed ({len(items)})")
    table.add_column("date", style="dim", width=8)
    if scored:
        table.add_column("score", width=5, justify="right", no_wrap=True)
    table.add_column("title", overflow="fold", min_width=24)
    table.add_column("salary", width=19, overflow="fold")

    width = console.width
    show_where = width >= 92
    show_level = width >= 100
    show_skills = width >= 110
    show_source = width >= 118
    if scored:  # score+persona already take the room the provenance used
        show_source = False
        show_skills = width >= 126
    if scored:
        table.add_column("persona", width=14, no_wrap=True)
    if show_where:
        table.add_column("where", width=16, overflow="fold")
    if show_level:
        table.add_column("lvl", width=7)
    if show_skills:
        table.add_column("sk", width=3, justify="right")
    if show_source:
        table.add_column("src", width=14)
        table.add_column("dup", width=4, justify="right")

    for item in items:
        row = [item["published_label"]]
        if scored:
            row.append(f"{item.get('score', 0):.2f}")
        row.extend(
            [
                f"{item['title']}\n[dim]{item['company'] or '-'}[/dim]",
                item["salary"],
            ]
        )
        if scored:
            row.append(item.get("persona") or "-")
        if show_where:
            row.append(", ".join(filter(None, [item["city"], item["work_format"]])) or "-")
        if show_level:
            row.append(item["experience"] or "-")
        if show_skills:
            row.append(str(len(item["skills"])) if item["skills"] else "-")
        if show_source:
            row.extend([item["source"], str(item["duplicates"])])
        table.add_row(*row)
    console.print(table)
    return 0


def cmd_stats(args: argparse.Namespace, settings: Settings) -> int:
    engine = _open_db(args, settings)
    with session_scope(engine) as session:
        total = session.exec(select(func.count()).select_from(Vacancy)).one()
        clusters = session.exec(
            select(func.count())
            .select_from(VacancyCluster)
            .where(VacancyCluster.primary_id.is_not(None))
        ).one()
        enriched = session.exec(
            select(func.count()).select_from(Vacancy).where(Vacancy.enriched_at.is_not(None))
        ).one()
        archived = session.exec(
            select(func.count()).select_from(Vacancy).where(Vacancy.is_active.is_(False))
        ).one()
        by_source = session.exec(
            select(Vacancy.source, func.count())
            .group_by(Vacancy.source)
            .order_by(func.count().desc())
        ).all()
        by_level = session.exec(
            select(Vacancy.experience, func.count())
            .group_by(Vacancy.experience)
            .order_by(func.count().desc())
        ).all()
        by_format = session.exec(
            select(Vacancy.work_format, func.count())
            .group_by(Vacancy.work_format)
            .order_by(func.count().desc())
        ).all()
        runs = session.exec(select(SourceRun).order_by(SourceRun.id.desc()).limit(10)).all()

    summary = Table(title="jobpilot stats")
    summary.add_column("metric")
    summary.add_column("value", justify="right")
    summary.add_row("vacancies stored", str(total))
    summary.add_row("unique clusters", str(clusters))
    summary.add_row("duplicates collapsed", str(max(total - clusters, 0)))
    summary.add_row("pages enriched", str(enriched))
    summary.add_row("postings archived", str(archived))
    console.print(summary)

    groups = (("by source", by_source), ("by level", by_level), ("by format", by_format))
    for title, rows in groups:
        table = Table(title=title)
        table.add_column("key")
        table.add_column("count", justify="right")
        for key, count in rows:
            table.add_row(str(key or "-"), str(count))
        console.print(table)

    if runs:
        history = Table(title="recent runs")
        for column in ("source", "fetched", "new", "dup", "errors", "when"):
            history.add_column(column)
        for run in runs:
            history.add_row(
                run.source,
                str(run.fetched),
                str(run.inserted),
                str(run.duplicates),
                str(run.errors),
                (run.finished_at or run.started_at).strftime("%d.%m %H:%M"),
            )
        console.print(history)
    return 0


def cmd_enrich(args: argparse.Namespace, settings: Settings) -> int:
    engine = _open_db(args, settings)
    limit = args.top
    if limit is None:
        limit = settings.enrich_max if args.all else settings.enrich_top
    limit = max(1, min(limit, settings.enrich_max))

    outcomes = enrich.run(
        settings,
        engine=engine,
        limit=limit,
        include_enriched=args.all or bool(args.ids),
        only_ids=list(args.ids or []) or None,
        rps=args.rps,
        dry_run=args.dry_run,
    )
    warning = next((item.title for item in outcomes if item.hh_id == "-"), None)
    outcomes = [item for item in outcomes if item.hh_id != "-"]
    if warning:
        console.print(f"[yellow]{warning}[/yellow]")
    if not outcomes:
        if not warning:
            console.print(
                "[yellow]nothing to enrich: every candidate already has a page snapshot[/yellow]"
            )
            return 0
        return 1

    title = "enrich (dry run)" if args.dry_run else "enrich"
    table = Table(title=f"{title} ({len(outcomes)})")
    table.add_column("hh id", style="dim", width=11, no_wrap=True)
    compact = console.width < 100
    if args.dry_run:
        table.add_column("score", justify="right", width=5, no_wrap=True)
    else:
        table.add_column("skills", justify="right", width=6, no_wrap=True)
        table.add_column("lvl", width=7, no_wrap=True)
        table.add_column("live", width=5, no_wrap=True)
        if not compact:
            table.add_column("time", justify="right", width=6, no_wrap=True)
    table.add_column("title", overflow="fold", min_width=20)

    failed = 0
    for item in outcomes:
        if item.error:
            failed += 1
        label = item.title if not item.error else f"{item.title}\n[red]{item.error}[/red]"
        if args.dry_run:
            table.add_row(item.hh_id, str(item.score), label)
        else:
            row = [
                item.hh_id,
                str(item.skills),
                item.experience or "-",
                "-" if item.error else ("yes" if item.is_active else "arch"),
            ]
            if not compact:
                row.append(f"{item.seconds:.1f}s")
            row.append(label)
            table.add_row(*row)
    console.print(table)
    if not args.dry_run:
        archived = sum(1 for item in outcomes if not item.error and not item.is_active)
        with_skills = sum(1 for item in outcomes if item.skills)
        console.print(
            f"enriched={len(outcomes) - failed} skills_found={with_skills} "
            f"archived={archived} errors={failed}"
        )
    return 1 if failed == len(outcomes) else 0


def cmd_shortlist(args: argparse.Namespace, settings: Settings) -> int:
    engine = _open_db(args, settings)
    try:
        with session_scope(engine) as session:
            rows = shortlist.shortlist(
                session,
                settings,
                limit=args.top,
                min_score=args.min_score,
                persona=args.persona,
                include_archived=args.show_archived,
            )
            duplicates = _dup_counts(session)
            items = []
            for row in rows:
                top = row.top
                if top is None:  # pragma: no cover - shortlist() already filters these
                    continue
                item = _feed_item(row.vacancy, duplicates)
                item["score"] = top.score
                item["persona"] = top.persona
                item["parts"] = {key: round(value, 3) for key, value in top.parts.items()}
                item["reasons"] = top.reasons
                item["gaps"] = top.gaps
                items.append(item)
    except ValueError as exc:
        console.print(f"[red]{exc}[/red]")
        return 1

    if args.json:
        console.print_json(json.dumps(items, ensure_ascii=False))
        return 0
    if not items:
        console.print(
            "[yellow]shortlist is empty: run `jobpilot enrich`, then lower --min-score[/yellow]"
        )
        return 1

    table = Table(title=f"jobpilot shortlist ({len(items)})")
    table.add_column("score", width=5, justify="right", no_wrap=True)
    table.add_column("persona", width=14, no_wrap=True)
    table.add_column("id", width=5, justify="right", no_wrap=True)
    table.add_column("title", overflow="fold")
    table.add_column("salary", width=17, overflow="fold")
    for item in items:
        table.add_row(
            f"{item['score']:.2f}",
            item["persona"],
            str(item["id"]),
            f"{item['title']}\n[dim]{item['company'] or '-'} · {item['city'] or '?'}"
            f" · {item['work_format'] or '?'}[/dim]",
            item["salary"],
        )
    console.print(table)

    if args.explain:
        for item in items:
            console.print(f"\n[bold]#{item['id']} {item['title']}[/bold]")
            for reason in item["reasons"]:
                console.print(f"  [green]+[/green] {reason}")
            for gap in item["gaps"]:
                console.print(f"  [yellow]-[/yellow] {gap}")
    return 0


def cmd_show(args: argparse.Namespace, settings: Settings) -> int:
    engine = _open_db(args, settings)
    with session_scope(engine) as session:
        vacancy = session.get(Vacancy, args.id)
        duplicates = _dup_counts(session) if vacancy else {}
    if vacancy is None:
        console.print(f"[red]no vacancy with id {args.id}[/red]")
        return 1

    row = shortlist.rank([vacancy], settings)[0]
    if args.json:
        item = _feed_item(vacancy, duplicates)
        item["matches"] = [match.as_dict() for match in row.matches]
        console.print_json(json.dumps(item, ensure_ascii=False))
        return 0

    lines = [
        f"[bold]{vacancy.title}[/bold]",
        f"{vacancy.company or '-'} · {vacancy.city or '?'} · "
        f"{vacancy.work_format or '?'} · {vacancy.experience or '?'}",
        f"salary: {vacancy.salary_label}" + (" (gross)" if vacancy.salary_gross else ""),
        f"skills: {', '.join(vacancy.skill_list) or '-'}",
        f"link: [blue]{vacancy.url}[/blue]",
        f"source: {vacancy.source} · cluster {vacancy.cluster_id} · "
        f"duplicates {duplicates.get(vacancy.cluster_id or 0, 1) - 1}",
    ]
    if vacancy.valid_through:
        lines.append(f"отклик до: {vacancy.valid_through:%d.%m.%Y}")
    if vacancy.enriched_at:
        lines.append(f"страница собрана: {vacancy.enriched_at:%d.%m %H:%M}")
    console.print(Panel("\n".join(lines), title=f"vacancy #{vacancy.id}"))

    table = Table(title="personas")
    for column in ("persona", "score", "skills", "level", "salary", "format", "status"):
        table.add_column(column, justify="right" if column == "score" else "left")
    for match in row.matches:
        parts = match.parts
        status = "[red]blocked[/red]" if match.blockers else "[green]ok[/green]"
        table.add_row(
            match.persona,
            f"{match.score:.2f}",
            f"{parts['skills']:.2f}",
            f"{parts['seniority']:.2f}",
            f"{parts['salary']:.2f}",
            f"{parts['format']:.2f}",
            status,
        )
    console.print(table)

    for match in row.matches:
        if not match.blockers:
            continue
        console.print(f"[red]{match.persona}: {', '.join(match.blockers)}[/red]")

    top = row.top
    if top:
        console.print(f"\n[bold]best: {top.persona} {top.score:.2f}[/bold]")
        for reason in top.reasons:
            console.print(f"  [green]+[/green] {reason}")
        for gap in top.gaps:
            console.print(f"  [yellow]-[/yellow] {gap}")

    if vacancy.description:
        excerpt = vacancy.description.strip()[:800]
        console.print(Panel(excerpt, title="description"))
    return 0


def cmd_open(args: argparse.Namespace, settings: Settings) -> int:
    engine = _open_db(args, settings)
    with session_scope(engine) as session:
        vacancy = session.get(Vacancy, args.id)
    if vacancy is None:
        console.print(f"[red]no vacancy with id {args.id}[/red]")
        return 1
    console.print(vacancy.url)
    if args.print or args.dry_run:
        return 0
    if not webbrowser.open(vacancy.url):
        console.print("[yellow]no browser here: open the url above manually[/yellow]")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="jobpilot", description="personal vacancy pipeline")
    parser.add_argument("--version", action="version", version=f"jobpilot {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    collect = sub.add_parser("collect", help="fetch sources and store vacancies")
    collect.add_argument("--source", action="append", metavar="ID", help="only these sources")
    collect.add_argument("--limit", type=int, default=0, help="max items per source")
    collect.add_argument("--db", help="override database url")
    collect.set_defaults(func=cmd_collect)

    feed = sub.add_parser("feed", help="show deduplicated vacancies")
    feed.add_argument("--limit", type=int, default=20)
    feed.add_argument("--remote", action="store_true", help="only remote vacancies")
    feed.add_argument("--level", action="append", metavar="LEVEL", help="middle/senior/...")
    feed.add_argument("--json", action="store_true", help="machine readable output")
    feed.add_argument("--score", action="store_true", help="rank by persona score")
    feed.add_argument(
        "--min-score", type=float, default=0.0, help="drop anything below this score"
    )
    feed.add_argument("--persona", metavar="ID", help="score against one persona")
    feed.add_argument(
        "--show-archived", action="store_true", help="include postings hh already archived"
    )
    feed.add_argument("--db", help="override database url")
    feed.set_defaults(func=cmd_feed)

    best = sub.add_parser("shortlist", help="best matches with reasons and gaps")
    best.add_argument("--top", type=int, default=10)
    best.add_argument("--min-score", type=float, default=0.0)
    best.add_argument("--persona", metavar="ID", help="only this persona")
    best.add_argument("--explain", action="store_true", help="print reasons and gaps")
    best.add_argument("--json", action="store_true")
    best.add_argument(
        "--show-archived", action="store_true", help="include postings hh already archived"
    )
    best.add_argument("--db", help="override database url")
    best.set_defaults(func=cmd_shortlist)

    show = sub.add_parser("show", help="one vacancy: fields, scores, reasons, gaps")
    show.add_argument("id", type=int, help="vacancy id from feed/shortlist")
    show.add_argument("--json", action="store_true")
    show.add_argument("--db", help="override database url")
    show.set_defaults(func=cmd_show)

    opener = sub.add_parser("open", help="open the vacancy url in a browser")
    opener.add_argument("id", type=int, help="vacancy id from feed/shortlist")
    opener.add_argument("--print", action="store_true", help="only print the url")
    opener.add_argument("--dry-run", action="store_true", help="alias of --print")
    opener.add_argument("--db", help="override database url")
    opener.set_defaults(func=cmd_open)

    stats = sub.add_parser("stats", help="coverage and source health")
    stats.add_argument("--db", help="override database url")
    stats.set_defaults(func=cmd_stats)

    enrich = sub.add_parser("enrich", help="fetch hh pages: skills, grade, archive state")
    enrich.add_argument("--top", type=int, default=None, help="pages this run")
    enrich.add_argument("--all", action="store_true", help="seed: include every candidate")
    enrich.add_argument("--ids", action="append", metavar="HH_ID", help="explicit hh ids")
    enrich.add_argument("--rps", type=float, default=None, help="requests per second")
    enrich.add_argument("--dry-run", action="store_true", help="show selection, no requests")
    enrich.add_argument("--db", help="override database url")
    enrich.set_defaults(func=cmd_enrich)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return args.func(args, Settings())


if __name__ == "__main__":
    raise SystemExit(main())
