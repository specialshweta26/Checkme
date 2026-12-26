"""Standalone fixed operations. No application imports, dynamic evaluation or customer scripts."""
import ast
import base64
import csv
import ctypes
import errno
import io
import json
import math
import operator
import os
import resource
import sys
import textwrap
from decimal import Decimal, localcontext

MAX_BYTES = 10 * 1024 * 1024
MAX_OUTPUT = 1024 * 1024
OPS = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul,
       ast.Div: operator.truediv, ast.FloorDiv: operator.floordiv, ast.Mod: operator.mod, ast.Pow: operator.pow}


def restrict(memory=128 << 20):
    """Load a default-deny Linux syscall filter before reading the request."""
    if sys.platform != "linux" or os.geteuid() == 0:
        raise RuntimeError("requires unprivileged Linux")
    for key, limit in ((resource.RLIMIT_CPU, 10), (resource.RLIMIT_AS, memory),
                       (resource.RLIMIT_CORE, 0), (resource.RLIMIT_FSIZE, 0)):
        resource.setrlimit(key, (limit, limit))
    lib = ctypes.CDLL("libseccomp.so.2")
    lib.seccomp_init.restype = ctypes.c_void_p
    ctx = ctypes.c_void_p(lib.seccomp_init(0x00050000 | errno.EPERM))
    if not ctx:
        raise RuntimeError("filter unavailable")
    for name in ("read write close fstat lseek brk mmap munmap mremap mprotect madvise "
                 "futex clock_gettime gettimeofday getrandom getpid gettid rt_sigreturn "
                 "rt_sigaction rt_sigprocmask sigaltstack exit exit_group").split():
        nr = lib.seccomp_syscall_resolve_name(name.encode())
        if nr >= 0 and lib.seccomp_rule_add(ctx, 0x7fff0000, nr, 0):
            raise RuntimeError("filter rule failed")
    if lib.seccomp_load(ctx):
        raise RuntimeError("filter load failed")


def number(value):
    if type(value) not in (float, int) or abs(value) > 10**80 or not math.isfinite(value):
        raise ValueError
    return value


def calc(node):
    if isinstance(node, ast.Constant):
        return number(node.value)
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.UAdd, ast.USub)):
        return calc(node.operand) * (-1 if isinstance(node.op, ast.USub) else 1)
    if isinstance(node, ast.BinOp) and type(node.op) in OPS:
        a, b = calc(node.left), calc(node.right)
        if isinstance(node.op, ast.Pow) and (type(b) is not int or abs(b) > 32):
            raise ValueError
        return number(OPS[type(node.op)](a, b))
    raise ValueError


def square_sum(first, last):
    if any(type(i) is not int or abs(i) > 10**9 for i in (first, last)):
        raise ValueError
    def prefix(n):
        return n * (n + 1) * (2*n + 1) // 6
    return prefix(last) - prefix(first - 1) if first <= last else 0


def expression(source, script=False):
    if len(source) > 1024 or not source.isascii():
        raise ValueError
    node = ast.parse(source.strip(), mode="eval").body
    if sum(1 for _ in ast.walk(node)) > 80:
        raise ValueError
    if script:
        match node:
            case ast.Call(func=ast.Name(id="print"), args=[inner], keywords=[]):
                node = inner
            case _:
                raise ValueError
    match node:
        case ast.Call(func=ast.Name(id="sum"), keywords=[], args=[ast.GeneratorExp(
            elt=term, generators=[ast.comprehension(target=ast.Name(id=var),
            iter=ast.Call(func=ast.Name(id="range"), args=args, keywords=[]), ifs=[], is_async=0)])]):
            if var in {"sum", "range", "print"} or len(args) not in (1, 2):
                raise ValueError
            match term:
                case ast.BinOp(left=ast.Name(id=a), op=ast.Mult(), right=ast.Name(id=b)) if a == b == var:
                    pass
                case ast.BinOp(left=ast.Name(id=a), op=ast.Pow(), right=ast.Constant(value=power)) if a == var and type(power) is int and power == 2:
                    pass
                case _:
                    raise ValueError
            bounds = [calc(x) for x in args]
            if any(type(x) is not int for x in bounds):
                raise ValueError
            return square_sum(bounds[0] if len(bounds) == 2 else 0, bounds[-1] - 1)
    return calc(node)


def records(raw, fmt):
    if fmt == "csv":
        reader = csv.DictReader(io.StringIO(raw.lstrip("\ufeff"), newline=""))
        if not reader.fieldnames or len(set(reader.fieldnames)) != len(reader.fieldnames):
            raise ValueError
        rows = reader
    elif fmt == "json":
        rows = json.loads(raw)
        if not isinstance(rows, list):
            raise ValueError
    else:
        raise ValueError
    keys = set()
    for index, row in enumerate(rows):
        if index >= 20000 or not isinstance(row, dict) or None in row:
            raise ValueError
        keys.update(row)
        if len(keys) > 64 or any(isinstance(x, (list, dict)) for x in row.values()):
            raise ValueError
        yield row


def excel(headers, rows):
    import xlsxwriter
    out = io.BytesIO()
    with xlsxwriter.Workbook(out, {"in_memory": True, "strings_to_formulas": False,
                                    "strings_to_urls": False}) as book:
        sheet = book.add_worksheet("Results")
        sheet.freeze_panes(1, 0)
        sheet.set_column(0, len(headers)-1, 22)
        bold = book.add_format({"bold": True, "bg_color": "#DDEDF0"})
        sheet.write_row(0, 0, headers, bold)
        for i, row in enumerate(rows, 1):
            values = [row.get(h) for h in headers]
            if any(len(str(v)) > 32000 for v in values):
                raise ValueError
            sheet.write_row(i, 0, values)
    return out.getvalue()


def pdf(headers, rows):
    # Simple paginated text report. Only hex strings are inserted into the content stream.
    lines = []
    for row in rows:
        text = " | ".join(f"{k}: {row.get(k, '')}" for k in headers)
        lines.extend(textwrap.wrap(text, width=92) or [""])
        if len(lines) > 1100:
            raise ValueError
    pages = [lines[i:i+55] for i in range(0, len(lines), 55)]
    refs = " ".join(f"{4+i*2} 0 R" for i in range(len(pages)))
    objects = ["<< /Type /Catalog /Pages 2 0 R >>", f"<< /Type /Pages /Count {len(pages)} /Kids [{refs}] >>",
               "<< /Type /Font /Subtype /Type1 /BaseFont /Courier /Encoding /WinAnsiEncoding >>"]
    for i, page in enumerate(pages):
        content = "BT /F 9 Tf 34 800 Td 13 TL\n" + "".join(
            "<"+line.encode("cp1252").hex()+"> Tj T*\n" for line in page) + "ET\n"
        objects.extend([f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Resources << /Font << /F 3 0 R >> >> /Contents {5+i*2} 0 R >>",
                        f"<< /Length {len(content)} >>\nstream\n{content}endstream"])
    buf = bytearray(b"%PDF-1.4\n")
    offsets = []
    for i, obj in enumerate(objects, 1):
        offsets.append(len(buf))
        buf.extend(f"{i} 0 obj\n{obj}\nendobj\n".encode())
    pos = len(buf)
    buf.extend(f"xref\n0 {len(objects)+1}\n0000000000 65535 f \n".encode())
    for off in offsets:
        buf.extend(f"{off:010d} 00000 n \n".encode())
    buf.extend(f"trailer\n<< /Size {len(objects)+1} /Root 1 0 R >>\nstartxref\n{pos}\n%%EOF\n".encode())
    return bytes(buf)


def operate(spec, raw):
    op = spec["operation"]
    if op in ("calculate", "script"):
        return {"value": expression(raw, op == "script")}
    if op == "sum_squares":
        return {"value": square_sum(spec["first"], spec["last"])}
    if op not in ("count", "sum", "average", "min", "max", "filter", "xlsx", "pdf"):
        raise ValueError
    group, column = spec.get("group_by"), spec.get("column")
    where = spec.get("where") or {}
    groups, selected = {}, []
    for row in records(raw, spec.get("format", "json")):
        if any(k not in row or str(row[k]) != str(v) for k, v in where.items()):
            continue
        if op in ("filter", "xlsx", "pdf"):
            selected.append(row)
            if len(selected) > 2000:
                raise ValueError
            continue
        key = str(row[group]) if group else "all"
        n, total = groups.get(key, (0, Decimal(0)))
        v = Decimal(1) if op == "count" else Decimal(str(row[column]))
        if not v.is_finite() or abs(v.adjusted()) > 80 or len(v.as_tuple().digits) > 80:
            raise ValueError
        if op in ("min", "max"):
            total = (min if op == "min" else max)(total, v) if n else v
        else:
            total += v
        groups[key] = (n+1, total)
    if op == "filter":
        return {"rows": selected}
    if op in ("xlsx", "pdf"):
        headers = list(dict.fromkeys(k for row in selected for k in row))
        if not headers or any(len(k) > 256 for k in headers):
            raise ValueError
        data = (excel if op == "xlsx" else pdf)(headers, selected)
        return {"file": base64.b64encode(data).decode(), "rows": len(selected)}
    return {"groups": {k: {"count": n, "value": str(v/n if op == "average" else v)}
                       for k, (n, v) in groups.items()}, "matched": sum(n for n, _ in groups.values())}


if __name__ == "__main__":
    if sys.argv[1:] == ["xlsx"]:
        import xlsxwriter
        excel(["test"], [{"test": "warmup"}])
    "warmup".encode("cp1252")
    restrict()
    try:
        header = sys.stdin.buffer.readline(8193)
        raw = sys.stdin.buffer.read(MAX_BYTES+1)
        if len(header) > 8192 or len(raw) > MAX_BYTES:
            raise ValueError
        with localcontext() as ctx:
            ctx.prec = 180
            result = operate(json.loads(header), raw.decode("utf8"))
        output = json.dumps(result, allow_nan=False)
        if len(output) > MAX_OUTPUT:
            raise ValueError
        print(output)
    except Exception:
        print('{"error":"Unsupported operation, invalid input or size limit reached"}')
