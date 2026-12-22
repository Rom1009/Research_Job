import json


def _format_list(items: list) -> str:
    """Chuyển list string hoặc list dict thành text ngắn gọn để in."""
    if not items:
        return "  (không có)"
    lines = []
    for x in items:
        if isinstance(x, dict):
            # Trường hợp must_have_gaps / nice_to_have_gaps là list dict
            label = x.get("skill") or x.get("name") or x.get("item") or str(x)
            count = x.get("count")
            lines.append(f"  - {label}" + (f" ({count} JD)" if count is not None else ""))
        else:
            lines.append(f"  - {x}")
    return "\n".join(lines)


def print_results(out: dict) -> None:
    """In bảng thuần text, không cần thư viện ngoài. Ưu tiên `final`, fallback về `ranked`."""
    print(f"\nĐã scrape {len(out.get('jobs', []))} JD, extract {len(out.get('jds', []))} JD")

    blocks = out.get("final") or out.get("ranked", [])
    is_final = bool(out.get("final"))
    label_mode = "TOP FINAL" if is_final else "RANKED (RRF)"

    for block in blocks:
        jobs = block["jobs"]
        print(f"\n=== [{label_mode}] {block['title']} ({len(jobs)} JD) ===")
        if not jobs:
            print("  (chưa có JD nào)")
            continue

        header = f"  {'#':<3}{'Công ty':<22}{'Vị trí':<28}{'rubric':>7}{'dense':>7}{'sparse':>8}{'rrf':>8}"
        print(header)
        for idx, j in enumerate(jobs, 1):
            rank = idx if is_final else j.get("rank", idx)
            rubric = j.get("rubric")
            rubric_str = f"{rubric['total']:.1f}" if isinstance(rubric, dict) and "total" in rubric else "-"
            print(
                f"  {rank:<3}{j['company'][:20]:<22}{j['title'][:26]:<28}"
                f"{rubric_str:>7}{j['score_dense']:>7.3f}{j['score_sparse']:>8.3f}{j['score_rrf']:>8.4f}"
            )
            print(f"     {j['url']}")

    fb = out.get("feedback")
    if fb:
        print("\n=== NHẬN XÉT (FEEDBACK) ===")
        print(f"Tóm tắt: {fb.get('summary', '')}")
        if fb.get("strengths"):
            print("Điểm mạnh:")
            print(_format_list(fb["strengths"]))
        if fb.get("gaps"):
            print("Điểm cần cải thiện:")
            print(_format_list(fb["gaps"]))
        if fb.get("must_have_gaps"):
            print("Thiếu kỹ năng bắt buộc (must-have):")
            print(_format_list(fb["must_have_gaps"]))
        if fb.get("nice_to_have_gaps"):
            print("Thiếu kỹ năng cộng thêm (nice-to-have):")
            print(_format_list(fb["nice_to_have_gaps"]))


def print_results_rich(out: dict) -> None:
    """Bảng đẹp, có màu và link bấm được (pip install rich)."""
    from rich.console import Console
    from rich.panel import Panel
    from rich.table import Table

    console = Console()
    console.print(f"Đã scrape [bold]{len(out.get('jobs', []))}[/] JD, extract [bold]{len(out.get('jds', []))}[/] JD")

    blocks = out.get("final") or out.get("ranked", [])
    is_final = bool(out.get("final"))
    tag = "TOP FINAL" if is_final else "RANKED"

    for block in blocks:
        jobs = block["jobs"]
        table = Table(title=f"[{tag}] {block['title']}  ({len(jobs)} JD)", title_style="bold cyan")
        table.add_column("#", justify="right")
        table.add_column("Công ty")
        table.add_column("Vị trí", overflow="fold")
        table.add_column("rubric", justify="right", style="bold green")
        table.add_column("dense", justify="right")
        table.add_column("sparse", justify="right")
        table.add_column("rrf", justify="right")
        table.add_column("Link")

        for idx, j in enumerate(jobs, 1):
            rank = idx if is_final else j.get("rank", idx)
            rubric = j.get("rubric")
            rubric_str = f"{rubric['total']:.1f}" if isinstance(rubric, dict) and "total" in rubric else "-"
            table.add_row(
                str(rank),
                j["company"],
                j["title"],
                rubric_str,
                f"{j['score_dense']:.3f}",
                f"{j['score_sparse']:.3f}",
                f"{j['score_rrf']:.4f}",
                f"[link={j['url']}]mở[/link]",
            )
        console.print(table)

    fb = out.get("feedback")
    if fb:
        parts = [f"[bold]Tóm tắt:[/] {fb.get('summary', '')}"]
        if fb.get("strengths"):
            parts.append("\n[bold green]Điểm mạnh:[/]\n" + _format_list(fb["strengths"]))
        if fb.get("gaps"):
            parts.append("\n[bold yellow]Điểm cần cải thiện:[/]\n" + _format_list(fb["gaps"]))
        if fb.get("must_have_gaps"):
            parts.append("\n[bold red]Thiếu bắt buộc (must-have):[/]\n" + _format_list(fb["must_have_gaps"]))
        if fb.get("nice_to_have_gaps"):
            parts.append("\n[bold cyan]Thiếu cộng thêm (nice-to-have):[/]\n" + _format_list(fb["nice_to_have_gaps"]))

        console.print(Panel("\n".join(parts), title="NHẬN XÉT (FEEDBACK)", border_style="magenta"))


def dump_debug(out: dict, path: str = "debug_output.json") -> None:
    """Ghi đầy đủ điểm từng JD, rubric, final và feedback ra file JSON."""
    payload = {
        "score": out.get("score", []),
        "ranked": out.get("ranked", []),
        "rubric": out.get("rubric", []),
        "final": out.get("final", []),
        "feedback": out.get("feedback", {}),
    }
    with open(path, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2, default=str)
    print(f"(chi tiết điểm: {path})")