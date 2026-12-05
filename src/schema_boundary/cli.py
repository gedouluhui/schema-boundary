"""Fail-closed CLI; output directories are strictly new-only."""
import argparse
import json
import os
import sys
from pathlib import Path

from . import __version__
from .engine import compare
from .io import InputError, read_json
from .openapi import compare_openapi
from .report import render_html


class Parser(argparse.ArgumentParser):
    def error(self,message): raise InputError('arguments: '+message)

    def _print_message(self,message,file=None):
        if not _write(sys.stdout if file is None else file,message):
            raise BrokenPipeError('cannot write stdout')


def _discard_stream(stream):
    """Prevent a failed buffered stream from raising again during shutdown."""
    try:
        fd=stream.fileno()
        with open(os.devnull,'w') as sink:
            os.dup2(sink.fileno(),fd)
        stream.flush()
    except (AttributeError,OSError,ValueError):
        pass


def _write(stream,text):
    try:
        stream.write(text)
        stream.flush()
        return True
    except (AttributeError,OSError,ValueError):
        _discard_stream(stream)
        return False


def _error(message, *, to_stderr=False):
    text=json.dumps({'schema_version':1,'status':'error','reason':message},ensure_ascii=True)+'\n'
    if to_stderr:
        _write(sys.stderr,text)
    elif not _write(sys.stdout,text):
        _write(sys.stderr,text)
    return 2


def _comparison_options(c):
    c.add_argument('--domain',type=Path,help='JSON domain options (see README)')
    c.add_argument('--output',type=Path,help='new directory for report.json/report.html/witness.json')
    c.add_argument('--accept-bounded',action='store_true',help='explicitly allow bounded-compatible to exit 0 instead of 3')
    c.add_argument('--timeout-ms',type=int,default=5000)
    c.add_argument('--rlimit',type=int,default=2000000)


def parser():
    p=Parser(prog='schema-boundary',description='Find schema compatibility counterexamples inside an explicit finite JSON domain.')
    p.add_argument('--version',action='version',version='%(prog)s '+__version__)
    sub=p.add_subparsers(dest='command',required=True)
    c=sub.add_parser('compare',help='find source-accepted, target-rejected JSON')
    c.add_argument('source',type=Path); c.add_argument('target',type=Path)
    _comparison_options(c)
    o=sub.add_parser('compare-openapi',help='compare one OpenAPI operation request body')
    o.add_argument('source',type=Path); o.add_argument('target',type=Path)
    o.add_argument('--method',required=True,help='HTTP method, for example POST')
    o.add_argument('--path',required=True,help='OpenAPI path, for example /search')
    _comparison_options(o)
    return p


def main(argv=None):
    try:
        args=parser().parse_args(argv)
        if args.output:
            if args.output.exists() or args.output.is_symlink(): raise InputError('output directory already exists; nothing is overwritten')
            if not args.output.parent.is_dir(): raise InputError('output parent does not exist')
        if args.command=='compare-openapi':
            old,new=read_json(args.source),read_json(args.target)
            report=compare_openapi(old,new,method=args.method,path=args.path,
                                   domain=read_json(args.domain) if args.domain else None,
                                   timeout_ms=args.timeout_ms,rlimit=args.rlimit)
        else:
            report=compare(read_json(args.source),read_json(args.target),domain=read_json(args.domain) if args.domain else None,
                           timeout_ms=args.timeout_ms,rlimit=args.rlimit)
        text=json.dumps(report,ensure_ascii=True,indent=2,allow_nan=False)+'\n'
        page=render_html(report)
        if args.output:
            # mkdir is the exclusive ownership operation. Never replace existing
            # files. I/O failure may leave a partial newly-created directory.
            args.output.mkdir()
            files={'report.json':text,'report.html':page}
            if report['status']=='counterexample': files['witness.json']=report['witness_json']+'\n'
            for name,body in files.items():
                with (args.output/name).open('x',encoding='utf8',newline='\n') as f: f.write(body)
        if not _write(sys.stdout,text):
            return _error('cannot write stdout',to_stderr=True)
        status=report['status']
        if status=='bounded-compatible': return 0 if args.accept_bounded else 3
        return {'counterexample':1,'empty-source':4}.get(status,2)
    except BrokenPipeError:
        return _error('cannot write stdout',to_stderr=True)
    except (InputError,OSError,ValueError) as exc:
        message=(exc.strerror or type(exc).__name__) if isinstance(exc,OSError) else str(exc)
        return _error(message)

if __name__=='__main__': raise SystemExit(main())
