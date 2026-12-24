import os
import subprocess

from dataclasses import dataclass

from .classifier import Classifier, format_labels
from .fs import write_file
from .header import extract_headers, format_header
from .html import HTMLVisitor, build_raw_text
from .merge import format_merged, merge_symbols
from .sections import build_version
from .svg import SVGVisitor, format_symbols
from .versions import split_versions


def run_command(command: list[str]) -> str:
    result = subprocess.run(
        command,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )

    if result.returncode != 0:
        error = result.stderr.strip() or f"exit code {result.returncode}"
        raise RuntimeError(f"`{command[0]}` failed: {error}")

    return result.stdout


def extract_rows(file_path: str, args, out_dir: str):
    html = run_command(["pdftotext", file_path, "-bbox", "-"])
    pages = HTMLVisitor(args).resolve_pages(html)
    raw_text, text_pages = build_raw_text(args, pages)
    write_file("raw.txt", raw_text, out_dir)
    return pages, text_pages


def extract_symbols(file_path: str, args, out_dir: str):
    svg = run_command(["pdftocairo", file_path, "-svg", "-"])
    symbols = SVGVisitor(args).resolve_symbols(svg)
    write_file("symbols.txt", format_symbols(symbols), out_dir)
    return symbols


def classify_rows(file_name: str, text_pages, args, out_dir: str):
    classifier = Classifier(file_name, args)
    labeled_pages = classifier.resolve_labels(text_pages)
    write_file("labels.txt", format_labels(text_pages, labeled_pages), out_dir)
    return labeled_pages


def resolve_headers(text_pages, labeled_pages, versions, args):
    return extract_headers(text_pages, labeled_pages, versions, args)


def write_headers(versions, headers, out_dir: str):
    for version, header in zip(versions, headers):
        name = f"header.{version.number}.txt" if len(versions) > 1 else "header.txt"
        write_file(name, format_header(header), out_dir)


def merge_row_symbols(pages, labeled_pages, symbols, out_dir: str):
    merged_rows = merge_symbols(pages, labeled_pages, symbols)
    write_file("merged.txt", format_merged(merged_rows), out_dir)
    return merged_rows


def resolve_sections(
    pages,
    text_pages,
    labeled_pages,
    versions,
    headers,
    merged_rows,
    symbols,
    file_name,
    out_dir,
):
    bodies = {}

    for index, version in enumerate(versions):
        next_version = versions[index + 1] if index + 1 < len(versions) else None
        result = build_version(
            version,
            next_version,
            pages,
            text_pages,
            labeled_pages,
            merged_rows,
            symbols,
            headers[index].time_signature,
            file_name,
            headers[index].key,
        )

        if result is None:
            continue

        headers[index].voices = result.voices
        name = f"body.{version.number}.txt" if len(versions) > 1 else "body.txt"
        write_file(name, result.text, out_dir)
        bodies[version.number] = result.text

    return bodies


def generate_vfa(base_name, versions, headers, bodies, out_dir: str):
    for index, version in enumerate(versions):
        body = bodies.get(version.number)

        if body is None:
            continue

        content = format_header(headers[index]) + "\n" + body
        name = (
            f"{base_name}.{version.number}.vfa"
            if len(versions) > 1
            else f"{base_name}.vfa"
        )
        write_file(name, content, out_dir)


@dataclass
class ProcessResult:
    file: str
    versions: int
    generated: int


def process_file(file_path: str, args) -> ProcessResult:
    file_name = os.path.basename(file_path)
    base_name = file_name.removesuffix(".pdf")
    out_dir = os.path.join(args.out_dir, base_name)

    if not os.path.exists(out_dir):
        os.mkdir(out_dir)

    # stage 1: Row extraction
    pages, text_pages = extract_rows(file_path, args, out_dir)

    # stage 2: Symbol extraction
    symbols = extract_symbols(file_path, args, out_dir)

    # stage 3: Row classification
    labeled_pages = classify_rows(file_name, text_pages, args, out_dir)

    # stage 4: Version splitting
    versions = split_versions(text_pages, labeled_pages)

    # stage 5: Header extraction
    headers = resolve_headers(text_pages, labeled_pages, versions, args)

    # stage 6: Symbol merging
    merged_rows = merge_row_symbols(pages, labeled_pages, symbols, out_dir)

    # stage 7: Section resolution
    bodies = resolve_sections(
        pages,
        text_pages,
        labeled_pages,
        versions,
        headers,
        merged_rows,
        symbols,
        file_name,
        out_dir,
    )

    # stage 8: File generation
    write_headers(versions, headers, out_dir)
    generate_vfa(base_name, versions, headers, bodies, out_dir)

    return ProcessResult(file_name, len(versions), len(bodies))
