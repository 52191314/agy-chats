#!/usr/bin/env python3
"""
agy-chats: Unified Antigravity Session Suite (TUI, Fuzzy Browser, Turn Forker, Tool Surgery, Workspace Relocation).

Combines agy-chats and agy-fork into a single, cohesive command-line and interactive terminal application.
Cross-platform: Windows, macOS, Linux.
"""

import sys
import os

# Ensure UTF-8 output on Windows consoles
if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if SCRIPT_DIR not in sys.path:
    sys.path.insert(0, SCRIPT_DIR)

import sqlite3
import re
import argparse
import subprocess
import shutil
from typing import Optional, List, Dict, Any, Tuple

from rich.console import Console
from rich.table import Table
from rich.panel import Panel
from rich.markup import escape
from rich.text import Text
from rich import box

from session_engine import (
    SessionReader,
    fork_session,
    move_conversation_workspace,
    list_workspaces,
    format_workspace_path,
    get_workspace_label,
    parse_time,
    format_relative,
    copy_to_clipboard,
    load_preview_view,
    toggle_preview_view,
    parse_preview_view,
    build_resume_cmd,
    DEFAULT_SUMMARIES_DB,
    DEFAULT_BRAIN_DIR,
    DEFAULT_CONV_DIR,
    sync_token_cache,
    get_session_tokens,
    get_all_sessions_tokens,
    format_token_count,
    format_cost,
    GEMINI_PRICING
)
from tui import (
    MainChatsTUI,
    TurnExplorerTUI,
    ToolCutterTUI,
    show_success_screen,
    show_transcript_pager,
    show_resume_command,
    run_move_flow,
    normalize_dir,
    build_directory_preview_lines,
    build_conversation_preview_lines,
    run_conversation_picker
)
import fzf_ui

console = Console()


# ==============================================================================
# Helper Functions
# ==============================================================================

def resolve_conversation(query: Optional[str]) -> Optional[str]:
    """Resolves a conversation query or partial UUID/title to a full UUID."""
    if not os.path.exists(DEFAULT_SUMMARIES_DB):
        return query

    if not query:
        # Default to latest conversation
        conn = sqlite3.connect(DEFAULT_SUMMARIES_DB)
        cur = conn.cursor()
        cur.execute("SELECT conversation_id FROM conversation_summaries WHERE step_count > 0 ORDER BY last_modified_time DESC LIMIT 1")
        row = cur.fetchone()
        conn.close()
        return row[0] if row else None

    q = query.strip()
    conn = sqlite3.connect(DEFAULT_SUMMARIES_DB)
    cur = conn.cursor()

    # Exact or prefix match on conversation_id
    cur.execute(
        "SELECT conversation_id FROM conversation_summaries WHERE conversation_id = ? OR conversation_id LIKE ? LIMIT 5",
        (q, f"{q}%")
    )
    matches = cur.fetchall()
    if len(matches) == 1:
        conn.close()
        return matches[0][0]

    # Match by title
    cur.execute(
        "SELECT conversation_id FROM conversation_summaries WHERE title = ? OR title LIKE ? LIMIT 5",
        (q, f"{q}%")
    )
    title_matches = cur.fetchall()
    conn.close()

    if len(title_matches) == 1:
        return title_matches[0][0]
    elif len(matches) > 1:
        return matches[0][0]
    elif len(title_matches) > 1:
        return title_matches[0][0]

    # Return raw query if no DB match (could be custom path)
    return q


def resume_conversation(cid: str, launch: bool = False):
    """Hands back the resume command for an Antigravity conversation (launches agy only with launch=True)."""
    if not launch:
        show_resume_command(cid)
        return
    console.print(f"\n[bold green]Resuming conversation [cyan]{cid}[/cyan]...[/bold green]\n")
    if sys.platform == "win32":
        subprocess.run(build_resume_cmd(cid), shell=True)
    else:
        os.execvp("agy", ["agy", "--conversation", cid])


def resume_latest(launch: bool = False):
    """Resumes (prints the resume command for) the most recent conversation."""
    cid = resolve_conversation(None)
    if not cid:
        console.print("[bold red]No conversations found to resume.[/bold red]")
        sys.exit(1)
    resume_conversation(cid, launch=launch)


def list_table(show_all: bool = False, limit: int = 0):
    """Prints a non-interactive tabular summary of conversations with token counts and estimated costs."""
    if not os.path.exists(DEFAULT_SUMMARIES_DB):
        console.print("[bold yellow]No conversation summaries database found.[/bold yellow]")
        return

    # Sync token cache
    sync_token_cache()
    tok_map = get_all_sessions_tokens()

    conn = sqlite3.connect(DEFAULT_SUMMARIES_DB)
    cur = conn.cursor()
    if show_all:
        cur.execute("""
            SELECT conversation_id, title, preview, step_count, last_modified_time, workspace_uris, agent_name
            FROM conversation_summaries ORDER BY last_modified_time DESC
        """)
    else:
        cur.execute("""
            SELECT conversation_id, title, preview, step_count, last_modified_time, workspace_uris, agent_name
            FROM conversation_summaries WHERE nesting_depth = 0 AND step_count > 0
            ORDER BY last_modified_time DESC
        """)
    rows = cur.fetchall()
    conn.close()

    if not rows:
        console.print("[yellow]No conversations found.[/yellow]")
        return

    if limit > 0:
        rows = rows[:limit]

    table = Table(title="Antigravity Conversations", expand=True, box=box.ROUNDED)
    table.add_column("ID", style="cyan", width=10)
    table.add_column("Steps", justify="right", width=7)
    table.add_column("Tokens", justify="right", style="magenta", width=9)
    table.add_column("Est. Cost", justify="right", style="green", width=10)
    table.add_column("Workspace", style="blue", width=16)
    table.add_column("Title / Snippet", style="white", ratio=1)

    total_steps = 0
    total_tokens = 0
    total_cost = 0.0

    for row in rows:
        cid, title, prev, step_count, last_mod, ws_uris, agent_name = row
        ws_label = get_workspace_label(ws_uris)
        eff_title = (title or "").strip()
        if not eff_title:
            if agent_name: eff_title = f"[{agent_name}]"
            elif prev: eff_title = prev.strip().splitlines()[0][:50]
            else: eff_title = "(Untitled Session)"

        tok_data = tok_map.get(cid, {})
        tot_tok = tok_data.get("total_tokens", 0)
        c_cost = tok_data.get("cost", 0.0)

        total_steps += step_count or 0
        total_tokens += tot_tok
        total_cost += c_cost

        tok_str = format_token_count(tot_tok)
        cost_str = format_cost(c_cost)

        table.add_row(
            cid[:8],
            str(step_count),
            tok_str,
            cost_str,
            escape(ws_label[:16]),
            escape(eff_title)
        )

    console.print(table)
    console.print(f"[dim]Total:[/dim] [bold cyan]{len(rows)}[/bold cyan] sessions • [bold magenta]{total_steps:,}[/bold magenta] steps • [bold magenta]{format_token_count(total_tokens)}[/bold magenta] tokens • [bold green]${total_cost:,.2f} USD[/bold green] [dim](Gemini 3.8 Flash est.)[/dim]\n")


def print_turns_table(reader: SessionReader, filter_q: str = ""):
    """Prints turns in a conversation non-interactively."""
    turns = reader.get_turns()
    table = Table(title=f"Turns in Session: {reader.cascade_id}", expand=True, box=box.ROUNDED)
    table.add_column("Turn #", justify="right", width=8, style="bold")
    table.add_column("Steps", justify="center", width=14)
    table.add_column("Tools", justify="center", width=7)
    table.add_column("User Prompt Snippet", ratio=1)

    matching = 0
    for t in turns:
        if filter_q and filter_q.lower() not in t["user_text"].lower():
            continue
        matching += 1
        prompt = t["user_text"].replace("\n", " ").strip()
        if len(prompt) > 85:
            prompt = prompt[:82] + "..."
        table.add_row(
            f"#{t['turn_index']}",
            f"{t['start_step']}..{t['end_step']}",
            str(t["tool_count"]) if t["tool_count"] > 0 else "-",
            escape(prompt)
        )

    console.print(table)
    console.print(f"[dim]Total matching turns: {matching} (of {len(turns)} total)[/dim]")


def print_tools_table(reader: SessionReader, turn_num: Optional[int] = None):
    """Prints tool calls and edits non-interactively."""
    turns = reader.get_turns()
    table = Table(title=f"Tool Calls & Edits in Session: {reader.cascade_id}", expand=True, box=box.ROUNDED)
    table.add_column("Turn #", justify="right", width=8, style="bold")
    table.add_column("Tool #", justify="right", width=8, style="bold yellow")
    table.add_column("Step", justify="center", width=8)
    table.add_column("Action", justify="center", width=12)
    table.add_column("Tool Invocation / Target / Command", ratio=1)

    total_tools = 0
    for t in turns:
        if turn_num is not None and t["turn_index"] != turn_num:
            continue
        for tl in t.get("tools", []):
            total_tools += 1
            ui_name = tl.get("ui_name", tl["tool_name"])
            if ui_name == "Edit":
                act = "[bold green]Edit[/bold green]"
            elif ui_name == "Bash":
                act = "[bold yellow]Bash[/bold yellow]"
            elif ui_name == "Read":
                act = "[bold cyan]Read[/bold cyan]"
            elif ui_name == "ManageTask":
                act = "[bold magenta]Task[/bold magenta]"
            else:
                act = f"[bold white]{ui_name}[/bold white]"

            table.add_row(
                f"#{t['turn_index']}",
                f"#{tl.get('tool_number', '?')}",
                str(tl["step_idx"]),
                act,
                escape(tl.get("full_label", tl.get("short_label", "")))
            )

    console.print(table)
    console.print(f"[dim]Total tools: {total_tools}[/dim]")


def show_cost_report():
    """Renders a comprehensive Rich dashboard of lifetime token consumption and estimated Gemini costs across all Antigravity sessions."""
    console.print("\n[bold cyan]Syncing Antigravity token cache...[/bold cyan]")
    stats = sync_token_cache()
    tok_map = get_all_sessions_tokens()

    if not os.path.exists(DEFAULT_SUMMARIES_DB):
        console.print("[bold yellow]No conversation summaries database found.[/bold yellow]")
        return

    conn = sqlite3.connect(DEFAULT_SUMMARIES_DB)
    cur = conn.cursor()
    cur.execute("""
        SELECT conversation_id, title, preview, step_count, last_modified_time, workspace_uris, agent_name
        FROM conversation_summaries ORDER BY last_modified_time DESC
    """)
    all_summaries = cur.fetchall()
    conn.close()

    total_sessions = len(all_summaries)
    sessions_with_tokens = sum(1 for s in tok_map.values() if s.get("total_tokens", 0) > 0)
    total_in = stats.get("input_tokens", 0)
    total_cache = stats.get("cache_read_tokens", 0)
    total_out = stats.get("output_tokens", 0)
    total_all = total_in + total_cache + total_out
    cost_pro = stats.get("cost_pro", 0.0)
    cost_flash = stats.get("cost_flash", 0.0)

    # 1. Executive Summary Panel
    summary_text = Text()
    summary_text.append("Lifetime Antigravity Token & Cost Overview\n\n", style="bold white")
    summary_text.append("  Total Conversations  : ", style="bold")
    summary_text.append(f"{total_sessions:,}\n", style="cyan")
    summary_text.append("  Sessions with Logs   : ", style="bold")
    summary_text.append(f"{sessions_with_tokens:,}\n\n", style="cyan")

    summary_text.append("  Input Tokens         : ", style="bold")
    summary_text.append(f"{total_in:,}\n", style="magenta")
    summary_text.append("  Context Cache Read   : ", style="bold")
    summary_text.append(f"{total_cache:,}\n", style="blue")
    summary_text.append("  Output Tokens        : ", style="bold")
    summary_text.append(f"{total_out:,}\n", style="yellow")
    summary_text.append("  Combined Processed   : ", style="bold")
    summary_text.append(f"{total_all:,}\n\n", style="bold white")

    summary_text.append("  Est. Commercial Value (Gemini 3.8 Flash) : ", style="bold")
    summary_text.append(f"${cost_flash:,.2f} USD\n", style="bold green")
    summary_text.append("  Est. Commercial Value (Gemini 2.5 Pro)   : ", style="bold")
    summary_text.append(f"${cost_pro:,.2f} USD\n", style="dim green")

    console.print(Panel(summary_text, title="[bold green]Antigravity Token Analytics[/bold green]", box=box.ROUNDED))

    # 2. Workspace Breakdown Table
    from collections import defaultdict
    ws_agg = defaultdict(lambda: {"count": 0, "steps": 0, "in": 0, "cache": 0, "out": 0, "cost_flash": 0.0, "cost_pro": 0.0})
    for row in all_summaries:
        cid, title, prev, step_count, last_mod, ws_uris, agent_name = row
        label = get_workspace_label(ws_uris)
        t = tok_map.get(cid, {})
        ws_agg[label]["count"] += 1
        ws_agg[label]["steps"] += step_count or 0
        ws_agg[label]["in"] += t.get("input_tokens", 0)
        ws_agg[label]["cache"] += t.get("cache_read_tokens", 0)
        ws_agg[label]["out"] += t.get("output_tokens", 0)
        ws_agg[label]["cost_flash"] += t.get("cost_flash", 0.0)
        ws_agg[label]["cost_pro"] += t.get("cost_pro", 0.0)

    ws_table = Table(title="Workspace Token & Cost Breakdown", expand=True, box=box.ROUNDED)
    ws_table.add_column("Workspace", style="cyan", width=25)
    ws_table.add_column("Chats", justify="right", width=6)
    ws_table.add_column("Steps", justify="right", width=7)
    ws_table.add_column("Input", justify="right", style="magenta", width=9)
    ws_table.add_column("Cache Read", justify="right", style="blue", width=11)
    ws_table.add_column("Output", justify="right", style="yellow", width=8)
    ws_table.add_column("Flash Cost", justify="right", style="bold green", width=11)
    ws_table.add_column("Pro Cost", justify="right", style="dim green", width=11)

    for ws, data in sorted(ws_agg.items(), key=lambda x: x[1]["cost_flash"], reverse=True)[:15]:
        ws_table.add_row(
            escape(ws[:25]),
            str(data["count"]),
            str(data["steps"]),
            format_token_count(data["in"]),
            format_token_count(data["cache"]),
            format_token_count(data["out"]),
            f"${data['cost_flash']:,.2f}" if data['cost_flash'] > 0 else "-",
            f"${data['cost_pro']:,.2f}" if data['cost_pro'] > 0 else "-"
        )
    console.print(ws_table)

    # 3. Top 15 Most Resource-Intensive Sessions
    top_table = Table(title="Top 15 Most Resource-Intensive Sessions", expand=True, box=box.ROUNDED)
    top_table.add_column("#", justify="right", width=3, style="dim")
    top_table.add_column("ID", style="cyan", width=10)
    top_table.add_column("Steps", justify="right", width=6)
    top_table.add_column("Total Tokens", justify="right", style="magenta", width=12)
    top_table.add_column("Flash Cost", justify="right", style="bold green", width=11)
    top_table.add_column("Pro Cost", justify="right", style="dim green", width=11)
    top_table.add_column("Workspace", style="blue", width=18)
    top_table.add_column("Title / Snippet", style="white", ratio=1)

    sorted_sessions = sorted(
        all_summaries,
        key=lambda r: tok_map.get(r[0], {}).get("total_tokens", 0),
        reverse=True
    )

    for rank, row in enumerate(sorted_sessions[:15], 1):
        cid, title, prev, step_count, last_mod, ws_uris, agent_name = row
        t = tok_map.get(cid, {})
        tot_tok = t.get("total_tokens", 0)
        c_flash = t.get("cost_flash", 0.0)
        c_pro = t.get("cost_pro", 0.0)
        ws_label = get_workspace_label(ws_uris)
        eff_title = (title or "").strip()
        if not eff_title:
            if agent_name: eff_title = f"[{agent_name}]"
            elif prev: eff_title = prev.strip().splitlines()[0][:40]
            else: eff_title = "(Untitled Session)"

        top_table.add_row(
            str(rank),
            cid[:8],
            str(step_count),
            format_token_count(tot_tok),
            f"${c_flash:,.2f}" if c_flash > 0 else "-",
            f"${c_pro:,.2f}" if c_pro > 0 else "-",
            escape(ws_label[:18]),
            escape(eff_title)
        )
    console.print(top_table)
    console.print()


# ==============================================================================
# FZF shell (claude-chats look): fzf in the top ~75%, shortcut bar + resume commands in the bottom ~25%
# ==============================================================================

_AGY_SELECT = """
    SELECT conversation_id, title, preview, step_count, last_modified_time,
           workspace_uris, agent_name, nesting_depth, parent_conversation_id
    FROM conversation_summaries {where} ORDER BY last_modified_time DESC
"""


def _query_rows(show_all: bool) -> List[Any]:
    if not os.path.exists(DEFAULT_SUMMARIES_DB):
        return []
    conn = sqlite3.connect(DEFAULT_SUMMARIES_DB)
    try:
        where = "" if show_all else "WHERE nesting_depth = 0 AND step_count > 0"
        return conn.execute(_AGY_SELECT.format(where=where)).fetchall()
    finally:
        conn.close()


def build_fzf_items(state: Dict[str, Any]) -> Tuple[str, int]:
    """fzf input for the conversation list, honoring state: show_all, limit (newest N) and group (by folder)."""
    show_all = bool(state.get("show_all"))
    rows = _query_rows(show_all)
    if not rows and not show_all:
        rows = _query_rows(True)

    tok_map = get_all_sessions_tokens()
    entries = []
    for cid, title, prev, step_count, last_mod, ws_uris, agent_name, depth, parent_id in rows:
        rel_time = format_relative(parse_time(last_mod))
        workspace = format_workspace_path(ws_uris)
        effective_title = (title or "").strip()
        if not effective_title:
            if agent_name:
                effective_title = f"[{agent_name}]"
            elif prev:
                effective_title = prev.strip().splitlines()[0][:50]
            else:
                effective_title = "(Untitled Session)"
        effective_title = effective_title.replace("\t", " ")

        tok_data = tok_map.get(cid, {})
        tot_tok = tok_data.get("total_tokens", 0)
        c_cost = tok_data.get("cost", 0.0)
        tok_str = format_token_count(tot_tok) if tot_tok > 0 else "-"
        cost_str = format_cost(c_cost) if c_cost > 0 else "-"

        tag = "\033[35m[agent]\033[0m" if agent_name else "\033[32m●\033[0m"
        display_col = (
            f"{tag} \033[36m{cid[:8]}\033[0m  "
            f"\033[1;37m{effective_title:<32}\033[0m  "
            f"\033[33m{rel_time:<9}\033[0m  "
            f"\033[34m{step_count:>3} stp\033[0m  "
            f"\033[35m{tok_str:>7}\033[0m  "
            f"\033[32m{cost_str:>6}\033[0m  "
            f"\033[2m{workspace}\033[0m"
        )
        dir_label, dir_path = normalize_dir(ws_uris)
        entries.append((cid, display_col, dir_label, dir_label, dir_path))
    return fzf_ui.assemble_items(entries, state)


def dir_preview_lines(group_id: str) -> List[Text]:
    """Overview of one workspace folder (the preview for a folder row in grouped mode)."""
    rows = [r for r in _query_rows(True) if r[7] == 0 and r[3] > 0 and normalize_dir(r[5])[0] == group_id]
    path = normalize_dir(rows[0][5])[1] if rows else ""
    return build_directory_preview_lines(group_id, path, rows, max_width=66)


def _log_cmd(st: Dict[str, Any], cmd: Optional[str]):
    """Adds a command to the resume-commands area (newest last)."""
    if not cmd:
        return
    if cmd in st["cmds"]:
        st["cmds"].remove(cmd)
    st["cmds"].append(cmd)
    st["copied"] = True


def _h_fork(cid: str, st: Dict[str, Any]):
    if not cid or fzf_ui.is_group(cid):
        return
    res = TurnExplorerTUI(cid).run()
    if res:
        show_success_screen(res)          # prints + clipboard-copies the new chat's resume command
        _log_cmd(st, res.get("resume_cmd"))


def _h_cut(cid: str, st: Dict[str, Any]):
    if not cid or fzf_ui.is_group(cid):
        return
    res = ToolCutterTUI(cid).run()
    if res:
        show_success_screen(res)
        _log_cmd(st, res.get("resume_cmd"))


def _h_move(cid: str, st: Dict[str, Any]):
    if cid and not fzf_ui.is_group(cid):
        run_move_flow(cid, [r for r in _query_rows(True) if r[0] == cid])


def _h_trans(cid: str, st: Dict[str, Any]):
    if cid and not fzf_ui.is_group(cid):
        show_transcript_pager(cid)


def _h_all(arg: str, st: Dict[str, Any]):
    st["show_all"] = not st["show_all"]


def _h_launch(cid: str, st: Dict[str, Any]) -> str:
    resume_conversation(cid, launch=True)
    return "quit"


SHELL_HANDLERS = {
    "fork": _h_fork,
    "cut": _h_cut,
    "move": _h_move,
    "trans": _h_trans,
    "all": _h_all,
    "launch": _h_launch,
}


def make_shell_config(launch: bool = False) -> "fzf_ui.ShellConfig":
    """The agy-chats flavor of the fzf shell: keys, shortcut bar, resume command."""
    return fzf_ui.ShellConfig(
        script=os.path.abspath(__file__),
        title="agy-chats",
        prompt="Resume Chat > ",
        bar_items=[
            ("Enter", "Copy Resume Cmd", "bold green"),
            ("f", "Fork", "cyan"),
            ("T", "Tool Cut", "bold yellow"),
            ("m", "Move", "magenta"),
            ("t", "Trans", "white"),
            ("y", "Copy ID", "blue"),
            ("a", "All/Subagents", "yellow"),
            ("g", "Group", "bold magenta"),
            ("#", "Limit", "bold yellow"),
            ("Space", "Fold/Unfold", "cyan", "group"),
            ("e/c", "Expand/Collapse All", "cyan", "group"),
            ("1", "Tools", "bold green"),
            ("2", "Replies", "bold green"),
            ("j/k", "Move", "dim"),
            ("J/K", "Scroll Preview", "green"),
            ("/", "Search", "white"),
            ("q", "Quit", "bold red"),
        ],
        keys={
            "f": "become(echo fork {1})",
            "T": "become(echo cut {1})",
            "m": "become(echo move {1})",
            "t": "become(echo trans {1})",
            "a": "become(echo all {1})",
        },
        resume_cmd=lambda sel: build_resume_cmd(sel) if sel else None,
        copy=copy_to_clipboard,
        launch=launch,
    )


def run_fzf_tui(initial_query: str = "", show_all: bool = False, launch: bool = False,
                limit: int = 0, group: bool = False) -> bool:
    """Runs the fzf shell. Returns False when the console can't be driven (caller falls back to the Rich TUI)."""
    if not os.path.exists(DEFAULT_SUMMARIES_DB):
        console.print("[bold red]Database not found.[/bold red]")
        return True

    def header_for(st: Dict[str, Any], count: int) -> str:
        # one line inside the (narrow) list pane: keep it under ~70 columns or fzf truncates it
        mode = "All (incl. subagents)" if st.get("show_all") else "Main Chats Only"
        lim = f"Top {st['limit']}" if st.get("limit") else "All"
        grp = "ON" if st.get("group") else "OFF"
        return f"{mode} | {count} chats | Limit: {lim} [#] | Group: {grp} [g]"

    return fzf_ui.run_shell(
        make_shell_config(launch),
        build_items=build_fzf_items,
        header_for=header_for,
        handlers=SHELL_HANDLERS,
        show_all=show_all,
        initial_query=initial_query,
        limit=limit,
        group=group,
    )


# ==============================================================================
# CLI Entry Point
# ==============================================================================

def main():
    parser = argparse.ArgumentParser(
        prog="agy-chats",
        description="Unified Antigravity Session Suite: browse, search, resume, branch/fork turns, tool surgery, and move workspaces."
    )
    parser.add_argument(
        "conversation",
        nargs="?",
        default=None,
        help="Optional conversation UUID, search query, or subcommand ('transcript', 'fork', 'move')."
    )
    parser.add_argument(
        "arg2",
        nargs="?",
        default=None,
        help="Secondary argument (e.g. conversation ID for transcript/fork, or target workspace for move)."
    )

    # Core Action Modes
    parser.add_argument(
        "-f", "--fork",
        action="store_true",
        help="Fork/branch session mode. Starts TurnExplorerTUI or picker."
    )
    parser.add_argument(
        "-T", "--tool", "--tools",
        dest="tool",
        nargs="?",
        const=True,
        default=None,
        help="Tool Cutter Mode: inspect and cut at individual edits and tool calls (e.g. '--tool' for TUI, or '--tool 9')."
    )
    parser.add_argument(
        "-m", "--move",
        nargs=2,
        metavar=("CONV", "TARGET_WORKSPACE"),
        help="Move/relocate conversation workspace (e.g. --move JB3 E:\\JB)."
    )
    parser.add_argument(
        "-w", "--workspaces",
        action="store_true",
        help="List all registered workspaces and session counts."
    )
    parser.add_argument(
        "-l", "--list",
        action="store_true",
        help="Print conversation list in tabular format with token counts and estimated costs, then exit."
    )
    parser.add_argument(
        "--cost", "-C",
        dest="show_cost",
        action="store_true",
        help="Display comprehensive token consumption and estimated Gemini cost analysis across all Antigravity sessions."
    )
    parser.add_argument(
        "--sync-tokens",
        action="store_true",
        help="Force rebuild/resync of the token & cost SQLite cache."
    )
    parser.add_argument(
        "-c", "--continue", "--last",
        dest="resume_last",
        action="store_true",
        help="Resume the most recent conversation immediately."
    )
    parser.add_argument(
        "-a", "--all",
        action="store_true",
        help="Show all conversations, including subagents and empty sessions."
    )
    parser.add_argument(
        "-n", "--limit", "--count",
        type=int,
        default=0,
        help="Limit number of sessions shown (e.g. -n 20, or 0 for all)."
    )
    parser.add_argument(
        "-g", "--group",
        action="store_true",
        help="Group sessions by workspace directory with expand/collapse."
    )

    # Surgical / Headless Parameters
    parser.add_argument(
        "--turn", "-t",
        type=int,
        default=None,
        help="Target turn number (1-based index) for headless cutting or tool cutter."
    )
    parser.add_argument(
        "--step",
        type=int,
        default=None,
        help="Exact step index to cut at (idx <= step will be preserved)."
    )
    parser.add_argument(
        "--cut",
        choices=["after", "before", "prompt"],
        default="after",
        help="Turn cut policy: 'after' (keep turn, discard future), 'before' (rewind), 'prompt' (keep prompt only)."
    )
    parser.add_argument(
        "--tool-cut",
        choices=["after", "before"],
        default="after",
        help="Tool cut policy when cutting at a tool: 'after' (keep tool result) or 'before' (rewind before tool call)."
    )
    parser.add_argument(
        "--list-turns",
        action="store_true",
        help="Print all turns non-interactively and exit."
    )
    parser.add_argument(
        "--list-tools",
        action="store_true",
        help="Print all tool calls and edits non-interactively and exit."
    )
    parser.add_argument(
        "--search", "-s",
        type=str,
        default=None,
        help="Filter turns matching text."
    )
    parser.add_argument(
        "--run", "-r",
        action="store_true",
        help="Automatically launch agy --conversation <NEW_UUID> immediately after forking."
    )
    parser.add_argument(
        "--no-brain",
        action="store_true",
        help="Do not copy artifacts and system logs from the brain directory when forking."
    )
    parser.add_argument(
        "--preview",
        metavar="CID",
        default=None,
        help="Print live preview for a conversation and exit."
    )
    parser.add_argument(
        "--fzf",
        action="store_true",
        help="Force fzf TUI if fzf is installed."
    )
    parser.add_argument(
        "--launch",
        action="store_true",
        help="Resume by actually launching agy instead of printing the resume command."
    )
    parser.add_argument(
        "--view",
        metavar="LIST",
        default=None,
        help="With --preview: comma list of extras to show ('tools', 'replies'; '' = prompts only). Overrides the saved view."
    )
    parser.add_argument(
        "--toggle-view",
        choices=["tools", "replies"],
        default=None,
        help=argparse.SUPPRESS  # Internal: used by fzf key bindings
    )
    parser.add_argument(
        "--tui",
        action="store_true",
        help="Use the built-in Rich split-pane TUI instead of the fzf-based browser."
    )
    # Internal: fzf key-binding callbacks (see fzf_ui.py)
    parser.add_argument("--fzf-key", default=None, help=argparse.SUPPRESS)
    parser.add_argument("--state", default=None, help=argparse.SUPPRESS)
    parser.add_argument("--sel", default="", help=argparse.SUPPRESS)

    args = parser.parse_args()

    # 0a. Flip a preview switch (fzf key binding) and exit
    if args.toggle_view:
        toggle_preview_view(args.toggle_view)
        return

    # 0b. fzf key-binding callback (modal keys, resume-commands area): prints the fzf action to run, if any.
    if args.fzf_key:
        out = fzf_ui.handle_key(make_shell_config(launch=args.launch), args.fzf_key, args.state, args.sel,
                                copy_id=copy_to_clipboard)
        sys.stdout.write(out)
        sys.stdout.flush()
        return

    # 0. Handle Live Preview Flag / Subcommand
    target_preview = args.preview or (args.arg2 if args.conversation == "preview" else None)
    if target_preview and fzf_ui.is_group(target_preview):
        # folder row in grouped mode: overview of that workspace folder
        console.print(Text("\n").join(dir_preview_lines(fzf_ui.decode_group(target_preview))), soft_wrap=True)
        return
    if target_preview:
        cid = resolve_conversation(target_preview)
        if cid:
            conn = sqlite3.connect(DEFAULT_SUMMARIES_DB)
            cur = conn.cursor()
            cur.execute("""
                SELECT conversation_id, title, preview, step_count, last_modified_time,
                       workspace_uris, agent_name, nesting_depth, parent_conversation_id
                FROM conversation_summaries WHERE conversation_id = ?
            """, (cid,))
            row = cur.fetchone()
            conn.close()
            if row:
                view = parse_preview_view(args.view) if args.view is not None else load_preview_view()
                lines = build_conversation_preview_lines(cid, row, view=view)
                # One render call (lines are already wrapped): per-line console.print is ~10x slower on big sessions.
                console.print(Text("\n").join(lines), soft_wrap=True)
            else:
                console.print(f"[bold red]Conversation {cid} not found.[/bold red]")
        return

    # 1. Handle Workspace Move CLI
    if args.move:
        cid_query, target_ws = args.move
        ok, msg = move_conversation_workspace(cid_query, target_ws)
        if ok:
            console.print(f"[bold green]✔[/bold green] {msg}")
        else:
            console.print(f"[bold red]✘[/bold red] {msg}")
            sys.exit(1)
        return

    # Handle Subcommand "move <conv> <target_ws>"
    if args.conversation == "move" and args.arg2:
        # If passed as 'agy-chats move JB3 E:\JB'
        # In this case arg2 is JB3, and sys.argv might contain E:\JB
        target_ws = sys.argv[-1] if len(sys.argv) > 3 else None
        if target_ws and target_ws != args.arg2:
            ok, msg = move_conversation_workspace(args.arg2, target_ws)
            if ok:
                console.print(f"[bold green]✔[/bold green] {msg}")
            else:
                console.print(f"[bold red]✘[/bold red] {msg}")
                sys.exit(1)
            return

    # 2. Handle Listing Workspaces
    if args.workspaces:
        ws_list = list_workspaces()
        table = Table(title="Antigravity Registered Workspaces", expand=True, box=box.ROUNDED)
        table.add_column("Workspace Label", style="bold yellow", width=22)
        table.add_column("Path / URI", style="cyan", ratio=1)
        table.add_column("Conversations", justify="right", width=14, style="bold green")
        for w in ws_list:
            table.add_row(w["label"], w["path"], str(w["count"]))
        console.print(table)
        return

    # 3. Handle Resume Latest
    if args.resume_last:
        resume_latest(launch=args.launch)
        return

    # 3b. Handle Cost Analytics & Token Sync CLI
    if args.conversation in ("cost", "tokens") or args.show_cost:
        show_cost_report()
        return

    if args.sync_tokens:
        console.print("[bold cyan]Re-syncing token cache...[/bold cyan]")
        st = sync_token_cache(force=True)
        console.print(f"[bold green]✔[/bold green] Synced {st['sessions']} sessions ({st['updated']} updated, {format_token_count(st['total_tokens'])} tokens, ${st['cost_flash']:.2f} Flash / ${st['cost_pro']:.2f} Pro est.)\n")
        return

    # 4. Handle List Table
    if args.list:
        list_table(show_all=args.all, limit=args.limit)
        return

    # 5. Handle Transcript View
    if args.conversation == "transcript" and args.arg2:
        cid = resolve_conversation(args.arg2)
        if cid:
            show_transcript_pager(cid)
        else:
            console.print(f"[bold red]Conversation not found:[/bold red] {args.arg2}")
        return

    # 6. Check for Subcommand "fork"
    if args.conversation == "fork":
        args.fork = True
        args.conversation = args.arg2

    # 7. Check Tool Mode & Headless Operation
    is_tool_mode = args.tool is not None
    has_tool_number = is_tool_mode and args.tool is not True

    # If tool, turn, step, or list flags are specified, enable fork mode
    if (is_tool_mode or args.list_turns or args.list_tools or
        args.step is not None or args.turn is not None or args.search is not None):
        args.fork = True

    # Check for direct headless forking
    is_headless = (
        args.search is not None or
        (args.turn is not None and not is_tool_mode) or
        args.step is not None or
        has_tool_number or
        args.list_turns or
        args.list_tools
    )

    # 8. Interactive vs Headless Dispatch
    if args.fork:
        # Target conversation ID
        target_cid = None
        if args.conversation:
            target_cid = resolve_conversation(args.conversation)

        # Non-interactive / headless listing
        if is_headless:
            if not target_cid:
                target_cid = resolve_conversation(None)
                if not target_cid:
                    console.print("[bold red]Error:[/bold red] No conversations found.")
                    sys.exit(1)

            reader = SessionReader(target_cid)

            if args.list_tools or (is_tool_mode and args.list_turns):
                print_tools_table(reader, turn_num=args.turn)
                return

            if args.list_turns:
                print_turns_table(reader, filter_q=args.search or "")
                return

            # Headless cut execution
            cut_step_idx = None
            turn_num = None
            desc = ""

            if has_tool_number:
                try:
                    target_tool_num = int(args.tool)
                except ValueError:
                    console.print(f"[bold red]Error:[/bold red] Invalid tool number '{args.tool}'. Expected an integer.")
                    sys.exit(1)

                turns = reader.get_turns()
                target_turn = None
                if args.turn is not None:
                    for t in turns:
                        if t["turn_index"] == args.turn:
                            target_turn = t
                            break
                    if not target_turn:
                        console.print(f"[bold red]Error:[/bold red] Turn #{args.turn} not found.")
                        sys.exit(1)
                else:
                    turns_with_tools = [t for t in turns if t.get("tools")]
                    if not turns_with_tools:
                        console.print("[bold red]Error:[/bold red] No tool calls found in this conversation.")
                        sys.exit(1)
                    target_turn = turns_with_tools[-1]

                tools = target_turn.get("tools", [])
                target_tool = next((tl for tl in tools if tl.get("tool_number") == target_tool_num), None)
                if not target_tool:
                    console.print(f"[bold red]Error:[/bold red] Tool #{target_tool_num} not found in Turn #{target_turn['turn_index']} (available: 1..{len(tools)}).")
                    sys.exit(1)

                turn_num = target_turn["turn_index"]
                if args.tool_cut == "after":
                    cut_step_idx = target_tool["step_idx"]
                    desc = f"Cut AFTER Tool #{target_tool_num} '{target_tool.get('short_label')}' (step {cut_step_idx})"
                else:
                    cut_step_idx = max(0, target_tool["step_idx"] - 1)
                    desc = f"Cut BEFORE Tool #{target_tool_num} '{target_tool.get('short_label')}' (step {cut_step_idx})"

            elif args.step is not None:
                cut_step_idx = args.step
                desc = f"Explicit step {cut_step_idx}"
            else:
                turns = reader.get_turns()
                target_turn = None
                if args.search:
                    matches = reader.search_turns(args.search)
                    if not matches:
                        console.print(f"[bold red]Error:[/bold red] No turn found matching search query: '{args.search}'")
                        sys.exit(1)
                    target_turn = matches[-1][1]
                elif args.turn is not None:
                    for t in turns:
                        if t["turn_index"] == args.turn:
                            target_turn = t
                            break
                    if not target_turn:
                        console.print(f"[bold red]Error:[/bold red] Turn #{args.turn} not found (total: {len(turns)}).")
                        sys.exit(1)
                else:
                    target_turn = turns[-1]

                turn_num = target_turn["turn_index"]
                if args.cut == "after":
                    cut_step_idx = target_turn["end_step"]
                    desc = f"Cut AFTER Turn #{turn_num} (step {cut_step_idx})"
                elif args.cut == "before":
                    cut_step_idx = max(0, target_turn["start_step"] - 1)
                    desc = f"Cut BEFORE Turn #{turn_num} (step {cut_step_idx})"
                elif args.cut == "prompt":
                    cut_step_idx = target_turn["start_step"]
                    desc = f"Cut at Prompt of Turn #{turn_num} (step {cut_step_idx})"

            console.print(f"[cyan]Forking conversation {reader.cascade_id} at {desc}...[/cyan]")
            try:
                res = fork_session(
                    reader.cascade_id,
                    cut_step_idx=cut_step_idx,
                    copy_brain=not args.no_brain
                )
                res["cut_description"] = desc
                res["turn_number"] = turn_num

                new_uuid = res["new_cascade_id"]
                resume_cmd = res["resume_cmd"]
                copy_to_clipboard(resume_cmd)

                console.print(Panel(
                    f"[bold green]Session Forked Successfully![/bold green]\n\n"
                    f"Source Session : [cyan]{reader.cascade_id}[/cyan]\n"
                    f"New Session UUID: [bold yellow]{new_uuid}[/bold yellow]\n"
                    f"Cut Point      : {desc}\n"
                    f"Steps Copied   : {res['copied_steps']} steps\n\n"
                    f"[bold white]Resume Command:[/bold white]\n"
                    f"  [bold green]{resume_cmd}[/bold green]\n\n"
                    f"[cyan][OK] Copied to clipboard![/cyan]",
                    title="Fork Success",
                    border_style="green"
                ))

                if args.run:
                    console.print(f"\n[bold green]Launching agy session...[/bold green]\n")
                    if sys.platform == "win32":
                        subprocess.run(f"agy --conversation {new_uuid}", shell=True)
                    else:
                        os.execvp("agy", ["agy", "--conversation", new_uuid])

            except Exception as e:
                console.print(f"[bold red]Fork failed:[/bold red] {e}")
                sys.exit(1)
            return

        # Interactive TUI Fork / Tool Mode
        if not target_cid:
            # Launch browser picker in fork or tool mode
            default_act = "tool" if is_tool_mode else "fork"
            picker = MainChatsTUI(
                show_all=args.all,
                default_action=default_act,
                target_turn=args.turn,
                limit=args.limit,
                group_by_dir=args.group
            )
            picker.run()
            return

        # Target conversation is specified: open explorer or cutter directly
        if is_tool_mode:
            cutter = ToolCutterTUI(target_cid, turn_index=args.turn)
            res = cutter.run()
        else:
            forker = TurnExplorerTUI(target_cid)
            if args.search:
                forker.update_filter(args.search)
            res = forker.run()

        if res:
            show_success_screen(res)
        return

    # 9. Direct Conversation ID Argument without flags
    if args.conversation:
        # Check if argument is a UUID or hex prefix
        if re.match(r"^[0-9a-fA-F\-]{6,}$", args.conversation):
            target_cid = resolve_conversation(args.conversation)
            if target_cid:
                resume_conversation(target_cid, launch=args.launch)
                return

    # 10. Default Launch: the fzf-based browser (claude-chats look) when fzf is available and we have a console;
    #     --tui (or no fzf / no console) uses the Rich split-pane TUI.
    sync_token_cache()
    if (args.fzf or not args.tui) and shutil.which("fzf") and sys.stdout.isatty():
        if run_fzf_tui(initial_query=args.conversation or "", show_all=args.all, launch=args.launch,
                       limit=args.limit, group=args.group):
            return

    initial_q = args.conversation or ""
    app = MainChatsTUI(
        show_all=args.all,
        initial_query=initial_q,
        default_action="resume",
        limit=args.limit,
        group_by_dir=args.group,
        launch=args.launch
    )
    app.run()


if __name__ == "__main__":
    main()
