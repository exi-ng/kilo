"""python3 -m kilo: EXI 2 from the command line."""

import argparse
import sys
from dataclasses import asdict
from xml.parsers.expat import ExpatError

from . import codec, exig, stream
from .bits import BitWriter
from .learn import learn, uses_xsi
from .options import Options, Unsupported
from .xmltext import read_xml, write_xml


def main():
    parser = argparse.ArgumentParser(prog="kilo", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)

    def command(name, help):
        p = commands.add_parser(name, help=help)
        p.add_argument("input", nargs="?", default="-")
        p.add_argument("-o", "--output", default="-")
        p.add_argument("-g", "--grammar", metavar="FILE",
                       help="an .exig file, or an EXIG document as XML")
        return p

    p = command("encode", "XML to EXI 2")
    p.add_argument("--xsd11", action="store_true", help="use XSD 1.1 datatypes")
    p.add_argument("--trim", action="store_true",
                   help="leave out white space beside elements")
    p.add_argument("--untyped", action="store_true",
                   help="learn a grammar with strings only")
    p.add_argument("--no-schema", action="store_true",
                   help="send an empty grammar, and learn as EXI 1 does")
    p.add_argument("--loose", action="store_true",
                   help="not strict: take what the grammar does not have")
    for name in ("comments", "pis", "prefixes"):
        p.add_argument(f"--{name}", action="store_true",
                       help=f"keep {name}; not strict")
    command("decode", "EXI 2, or bit-packed EXI 1, to XML")
    command("grammar", "the grammar in an EXI 2 or .exig file, as XML")
    command("info", "what an EXI 2 file is made of")
    args = parser.parse_args()
    try:
        write(args.output, globals()[args.command](args, read(args.input)))
    except (ValueError, EOFError, Unsupported, OSError, ExpatError) as error:
        sys.exit(f"kilo: {error}")


def read(path):
    if path == "-":
        return sys.stdin.buffer.read()
    with open(path, "rb") as file:
        return file.read()


def write(path, data):
    if isinstance(data, str):
        data = data.encode()
    if path == "-":
        sys.stdout.buffer.write(data)
    else:
        with open(path, "wb") as file:
            file.write(data)


def given(path):
    """The grammars in a file, whichever form it has."""
    octets = read(path)
    if octets.lstrip()[:1] == b"<":
        return exig.grammars(read_xml(octets, trim=True))
    return stream.read_exig(octets)


def encode(args, octets):
    events = read_xml(octets, trim=args.trim, comments=args.comments,
                      pis=args.pis)
    if args.grammar:
        grammars = given(args.grammar)
    elif args.no_schema:
        grammars = exig.shipped("empty")
    else:
        grammars = learn(events, typed=not args.untyped)
    loose = (args.loose or args.no_schema or args.comments or args.pis
             or args.prefixes
             or not args.grammar and uses_xsi(events))
    return stream.encode(events, grammars, Options(
        strict=not loose, xsd11=args.xsd11, comments=args.comments, pis=args.pis,
        prefixes=args.prefixes))


def decode(args, octets):
    grammars = given(args.grammar) if args.grammar else None
    return write_xml(stream.decode(octets, grammars))


def grammar(args, octets):
    if stream.get_header(octets)[0] == 1:
        grammars = stream.read_exig(octets)
    else:
        grammars = stream.open_stream(octets).grammars
    return write_xml(grammars.document)


def info(args, octets):
    opened = stream.open_stream(octets)
    version, options, _ = stream.get_header(octets)
    chosen = [f"{name}={value}"
              for name, value in asdict(options or Options()).items()
              if value not in (None, False)]
    lines = [f"version    {version}",
             f"options    {' '.join(chosen) or 'default'}"]
    if version == 2:
        start = opened.inp.position // 8
        out = BitWriter()
        codec.encode_body(out, opened.grammars.document,
                          exig.shipped("exig-2", xsd11=opened.options.xsd11),
                          Options(strict=True))
        out.align()
        lines += [f"header     {start - len(out.octets)} octets",
                  f"grammar    {len(out.octets)} octets",
                  f"document   {len(octets) - start} octets"]
    return "\n".join(lines) + "\n"


if __name__ == "__main__":
    main()
