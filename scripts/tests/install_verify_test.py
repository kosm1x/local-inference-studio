"""Tests for the supply-chain pins: models/manifest.json and the llama.cpp zip digests
pinned in scripts/install.ps1; serve.ps1's start checks over them (binary pins, the
once-per-boot GGUF hash) and its -Web log level (S-O1, S-O2, S-L1). Run from the repo root:
  python -I scripts/tests/install_verify_test.py           (size checks, no hashing of GGUFs)
  python -I scripts/tests/install_verify_test.py --full    (also hashes the default GGUF)
  python -I scripts/tests/install_verify_test.py --root DIR (check another tree's files)

No network. install.ps1 runs only as -SkipVerify -WhatIf (no -SkipVerifyAck: must throw
before anything is fetched) and -VerifyZip; serve.ps1 runs only as -VerifyOnly or
-PrintArgs (or is refused before either), in temp trees with fake binaries, so no server
starts and no key file is written. A file that is not on disk is reported as SKIP.
Exit 0 = all pass.
"""
import hashlib
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import zipfile

sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.abspath(__file__))


def sha256(path):
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        for chunk in iter(lambda: f.read(1 << 22), b''):
            h.update(chunk)
    return h.hexdigest()


def free_port():
    with socket.socket() as s:
        s.bind(('127.0.0.1', 0))
        return s.getsockname()[1]


def pwsh_file(script, *args):
    r = subprocess.run(['pwsh', '-NoProfile', '-NonInteractive', '-File', script] + list(args),
                       capture_output=True, text=True, timeout=180)
    return r.returncode, r.stdout + r.stderr


def q(s):
    return "'" + s.replace("'", "''") + "'"


GGUF = b'GGUF fake model for the serve.ps1 hash check\n' * 64
LLAMA_ZIP = 'llama-b11868-bin-win-cuda-13.4-x64.zip'
FAKES = {'llama-server.exe': b'fake llama-server.exe\n',
         'llama-server-impl.dll': b'fake impl dll\n'}


def release_span(inst, release):
    """(start, end) of the body of release's table in install.ps1's $pinned."""
    m = re.search(r"'" + re.escape(release) + r"'\s*=\s*@\{(.*?)\n\s*\}", inst, re.S)
    return m.span(1) if m else (0, 0)


def release_pins(inst, release):
    """{name: sha256} of the server binaries pinned for release in install.ps1."""
    a, b = release_span(inst, release)
    return dict(re.findall(r"'(llama-server(?:-impl)?\.(?:exe|dll))'\s*=\s*'([0-9a-f]{64})'",
                           inst[a:b]))


def serve_tree(tmp, root, tag=None, fake_pins=False, entry=True, sha=None, size=None,
               pin_releases=('b11868',)):
    """A temp tree: serve.ps1, install.ps1 (the server pins of each release in
    pin_releases replaced by the fakes' when fake_pins), fake bin/llama-server.exe and
    -impl.dll, a fake GGUF and a scratch manifest listing it (entry=False: listing
    another file)."""
    t = os.path.join(tmp, 'repo')
    for d in ('scripts', 'bin', 'logs', 'models/test'):
        os.makedirs(os.path.join(t, d), exist_ok=True)
    shutil.copy(os.path.join(root, 'scripts', 'serve.ps1'), os.path.join(t, 'scripts'))
    with open(os.path.join(root, 'scripts', 'install.ps1'), encoding='utf-8', newline='') as f:
        inst = f.read()
    for name, data in FAKES.items():
        with open(os.path.join(t, 'bin', name), 'wb') as f:
            f.write(data)
        if fake_pins:
            digest = hashlib.sha256(data).hexdigest()
            for rel in pin_releases:
                a, b = release_span(inst, rel)
                inst = inst[:a] + re.sub(r"('" + re.escape(name) + r"'\s*=\s*')[0-9a-f]{64}'",
                                         lambda m: m.group(1) + digest + "'", inst[a:b]) + inst[b:]
    with open(os.path.join(t, 'scripts', 'install.ps1'), 'w', encoding='utf-8', newline='') as f:
        f.write(inst)
    if tag:
        with open(os.path.join(t, 'bin', 'llama-release.txt'), 'w') as f:
            f.write(tag + '\n')
    with open(os.path.join(t, 'models', 'test', 'fake.gguf'), 'wb') as f:
        f.write(GGUF)
    e = {'path': 'models/test/fake.gguf' if entry else 'models/test/other.gguf',
         'size': size if size is not None else len(GGUF),
         'sha256': sha or hashlib.sha256(GGUF).hexdigest()}
    with open(os.path.join(t, 'models', 'test-manifest.json'), 'w') as f:
        json.dump({'files': [e]}, f)
    return t


def serve(t, *extra):
    return pwsh_file(os.path.join(t, 'scripts', 'serve.ps1'), '-Port', str(free_port()),
                     '-Model', 'models/test/fake.gguf',
                     '-ModelManifest', 'models/test-manifest.json', *extra)


def probe(sp, fn, body):
    """Run body in pwsh after dot-sourcing function fn extracted from serve.ps1 sp."""
    script = ("$ast = [Management.Automation.Language.Parser]::ParseFile(" + q(sp)
              + ", [ref]$null, [ref]$null); "
              "$ast.FindAll({ $args[0] -is "
              "[Management.Automation.Language.FunctionDefinitionAst] -and "
              f"$args[0].Name -eq '{fn}' }}, $true) | "
              "ForEach-Object { . ([scriptblock]::Create($_.Extent.Text)) }; " + body)
    r = subprocess.run(['pwsh', '-NoProfile', '-NonInteractive', '-Command', script],
                       capture_output=True, text=True, timeout=120)
    return r.returncode, r.stdout + r.stderr


def serve_checks(root, check):
    """S-O1, S-O2 and S-L1 over serve.ps1 and install.ps1 from root."""
    def want(cond, msg, rc, out):
        check(cond, f'{msg}: rc={rc} {out}')

    def no_key(t, what):
        check(not os.path.exists(os.path.join(t, 'logs', 'api-key')), f'{what} wrote the key file')

    inst_path = os.path.join(root, 'scripts', 'install.ps1')
    with open(inst_path, encoding='utf-8') as f:
        inst = f.read()
    pins = release_pins(inst, 'b11868')
    check(set(pins) == set(FAKES), f'install.ps1 b11868 server pins: {pins}')
    pins13 = release_pins(inst, 'b13001')
    check(set(pins13) == set(FAKES) and not set(pins.values()) & set(pins13.values()),
          f'install.ps1 b13001 server pins: {pins13}')
    pin_exe = pins.get('llama-server.exe', '?')
    for sub, rel_pins in (('', pins), ('b13001', pins13)):
        for name, pin in rel_pins.items():
            b = os.path.join(root, 'bin', sub, name)
            if os.path.isfile(b):
                check(sha256(b) == pin, f'bin/{sub + "/" if sub else ""}{name} differs from its pin')
            else:
                print(f'SKIP bin/{sub + "/" if sub else ""}{name}: not on disk')
    z = os.path.join(root, 'bin', '.download', LLAMA_ZIP)
    if os.path.isfile(z):
        with zipfile.ZipFile(z) as zf:
            for name, pin in pins.items():
                check(hashlib.sha256(zf.read(name)).hexdigest() == pin,
                      f'{name} in {LLAMA_ZIP} differs from its pin')

    # install.ps1 -VerifyZip: the install's own check, offline
    with tempfile.TemporaryDirectory() as tmp:
        bad = os.path.join(tmp, LLAMA_ZIP)
        with open(bad, 'wb') as f:
            f.write(b'not the release zip')
        rc, out = pwsh_file(inst_path, '-VerifyZip', bad)
        want(rc != 0 and 'SHA256 mismatch' in out and '6b39772ceb8668e8' in out
             and hashlib.sha256(b'not the release zip').hexdigest() in out,
             '-VerifyZip on a wrong zip must throw with both hashes', rc, out)
        other = os.path.join(tmp, 'unpinned.zip')
        shutil.copy(bad, other)
        rc, out = pwsh_file(inst_path, '-VerifyZip', other)
        want(rc != 0 and 'No pinned SHA256' in out, '-VerifyZip on an unpinned name must throw',
             rc, out)
        bad13 = os.path.join(tmp, 'llama-b13001-bin-win-cuda-13.5-x64.zip')
        shutil.copy(bad, bad13)
        rc, out = pwsh_file(inst_path, '-LlamaRelease', 'b13001', '-VerifyZip', bad13)
        want(rc != 0 and 'SHA256 mismatch' in out and 'e51be2be232505f4' in out,
             '-VerifyZip -LlamaRelease b13001 on a wrong zip must throw with the b13001 pin', rc, out)
        rc, out = pwsh_file(inst_path, '-VerifyZip', bad13)
        want(rc != 0 and 'No pinned SHA256' in out,
             '-VerifyZip without -LlamaRelease must not take the b13001 pins', rc, out)
    # W1: a release other than the default needs -BinDir, refused before any fetch or
    # extract (-SkipVerify -SkipVerifyAck -WhatIf: no network, nothing written); on a copy
    with tempfile.TemporaryDirectory() as tmp:
        os.makedirs(os.path.join(tmp, 'repo', 'scripts'))
        ip = os.path.join(tmp, 'repo', 'scripts', 'install.ps1')
        shutil.copy(inst_path, ip)
        dry = ('-SkipVerify', '-SkipVerifyAck', '-WhatIf')
        rc, out = pwsh_file(ip, '-LlamaRelease', 'b13001', '-Cuda', '13.5', *dry)
        want(rc != 0 and 'pass -BinDir' in out and 'bin\\b13001' in out,
             'install -LlamaRelease b13001 without -BinDir must refuse', rc, out)
        alt = os.path.join(tmp, 'repo', 'bin', 'b13001')
        rc, out = pwsh_file(ip, '-LlamaRelease', 'b13001', '-Cuda', '13.5', '-BinDir', alt, *dry)
        want(rc == 0 and 'pass -BinDir' not in out, 'install -LlamaRelease b13001 -BinDir: no refusal',
             rc, out)
        for extra in ((), ('-LlamaRelease', 'b11868')):
            rc, out = pwsh_file(ip, *extra, *dry)
            want(rc == 0 and 'pass -BinDir' not in out, f'install {extra}: the default release must '
                 'not need -BinDir', rc, out)
        check(not os.path.exists(os.path.join(tmp, 'repo', 'bin')), 'install -WhatIf wrote bin')
    if os.path.isfile(z):
        rc, out = pwsh_file(inst_path, '-VerifyZip', z)
        want(rc == 0 and 'SHA256 OK (pinned)' in out, '-VerifyZip on the real zip', rc, out)
    else:
        print(f'SKIP -VerifyZip {LLAMA_ZIP}: not on disk')

    # S-O1: serve.ps1 checks llama-server.exe and -impl.dll against those pins
    fake_exe = hashlib.sha256(FAKES['llama-server.exe']).hexdigest()
    with tempfile.TemporaryDirectory() as tmp:  # no tag, exe matches no pin
        t = serve_tree(tmp, root)
        rc, out = serve(t, '-VerifyOnly')
        want(rc != 0 and 'matches no release pinned' in out and fake_exe in out and pin_exe in out,
             'serve: unpinned exe without a tag must refuse with both hashes', rc, out)
        want('and bin\\llama-release.txt is absent;' in out,
             'serve: without -BinDir the refusal keeps the bin\\llama-release.txt text (N2)', rc, out)
        no_key(t, 'serve -VerifyOnly')
    with tempfile.TemporaryDirectory() as tmp:  # tag b11868, exe differs from its pin
        t = serve_tree(tmp, root, tag='b11868')
        rc, out = serve(t, '-VerifyOnly')
        want(rc != 0 and 'refusing to start' in out
             and f'llama-server.exe sha256 {fake_exe}, pinned for b11868 {pin_exe}' in out,
             'serve: exe pin mismatch must refuse', rc, out)
    with tempfile.TemporaryDirectory() as tmp:  # a release with no pin warns and goes on
        t = serve_tree(tmp, root, tag='b99999')
        rc, out = serve(t, '-VerifyOnly')
        want(rc == 0 and 'WARNING no llama-server.exe pin for release b99999' in out
             and fake_exe in out, 'serve: a missing pin must warn and go on', rc, out)
    with tempfile.TemporaryDirectory() as tmp:  # pins equal the binaries; then the dll differs
        t = serve_tree(tmp, root, fake_pins=True)
        rc, out = serve(t, '-VerifyOnly')
        want(rc == 0 and 'binaries match the b11868 pins (llama-server.exe, '
             'llama-server-impl.dll)' in out, 'serve: pinned binaries must pass', rc, out)
        with open(os.path.join(t, 'bin', 'llama-server-impl.dll'), 'ab') as f:
            f.write(b'x')
        rc, out = serve(t, '-VerifyOnly')
        want(rc != 0 and 'llama-server-impl.dll sha256' in out,
             'serve: a dll pin mismatch must refuse', rc, out)
    with tempfile.TemporaryDirectory() as tmp:  # the release is pinned, the dll is not
        t = serve_tree(tmp, root, fake_pins=True)
        ip = os.path.join(t, 'scripts', 'install.ps1')
        with open(ip, encoding='utf-8', newline='') as f:
            inst_t = f.read()
        with open(ip, 'w', encoding='utf-8', newline='') as f:
            f.write(re.sub(r"\r?\n\s*'llama-server-impl\.dll'\s*=\s*'[0-9a-f]{64}'", '', inst_t))
        rc, out = serve(t, '-VerifyOnly')
        want(rc == 0 and 'WARNING llama-server binaries match the b11868 pins (llama-server.exe); '
             'no b11868 pin for llama-server-impl.dll (sha256 '
             + hashlib.sha256(FAKES['llama-server-impl.dll']).hexdigest() in out,
             'serve: a pinned release with no dll pin must warn and go on', rc, out)
        # install.ps1 unreadable as pins: refuse, never pass unchecked
        for what, head, msg in (('no $pinned', '$pinnedX = @{', 'no $pinned table'),
                                ('a string', "$pinned = 'x'\n$u = @{", 'no $pinned table'),
                                ('not constant', '$pinned = @{ x = (Get-Date) }\n$u = @{',
                                 'check failed')):
            with open(ip, 'w', encoding='utf-8', newline='') as f:
                f.write(inst_t.replace('$pinned = @{', head, 1))
            rc, out = serve(t, '-VerifyOnly')
            want(rc != 0 and 'refusing to start' in out and msg in out,
                 f'serve: install.ps1 with {what} must refuse', rc, out)
        os.remove(ip)
        rc, out = serve(t, '-VerifyOnly')
        want(rc != 0 and 'install.ps1 not found' in out, 'serve: a missing install.ps1 must refuse',
             rc, out)

    # S-O2: the GGUF hash, at most once per boot
    good = hashlib.sha256(GGUF).hexdigest()
    with tempfile.TemporaryDirectory() as tmp:  # hash, marker, no rehash, another boot rehashes
        t = serve_tree(tmp, root, fake_pins=True)
        marker = os.path.join(t, 'logs', 'model-verify.json')
        rc, out = serve(t, '-VerifyOnly')
        want(rc == 0 and 'model sha256 matches' in out and os.path.isfile(marker),
             'serve: a matching GGUF must pass and write the marker', rc, out)
        no_key(t, 'serve -VerifyOnly')
        rc, out = serve(t, '-VerifyOnly')
        want(rc == 0 and 'verified earlier this boot' in out,
             'serve: the second run must take the marker', rc, out)
        gguf = os.path.join(t, 'models', 'test', 'fake.gguf')
        st = os.stat(gguf)
        os.utime(gguf, ns=(st.st_atime_ns, st.st_mtime_ns + 10 ** 10))
        rc, out = serve(t, '-VerifyOnly')
        want(rc == 0 and 'model sha256 matches' in out,
             'serve: a new mtime must rehash, not take the marker', rc, out)
        st = os.stat(gguf)
        with open(gguf, 'r+b') as f:  # same size, same mtime: only a rehash would see it
            f.write(b'X')
        os.utime(gguf, ns=(st.st_atime_ns, st.st_mtime_ns))
        rc, out = serve(t, '-VerifyOnly')
        want(rc == 0 and 'verified earlier this boot' in out,
             'serve: the marker must skip the hash', rc, out)
        with open(marker, encoding='utf-8-sig') as f:
            m = json.load(f)
        m['boot'] = 0
        with open(marker, 'w') as f:
            json.dump(m, f)
        bad = hashlib.sha256(b'X' + GGUF[1:]).hexdigest()
        rc, out = serve(t, '-VerifyOnly')
        want(rc != 0 and f'sha256 {bad},' in out and f'says {good}' in out,
             'serve: another boot must rehash and refuse with both hashes', rc, out)
    with tempfile.TemporaryDirectory() as tmp:  # wrong sha256
        t = serve_tree(tmp, root, fake_pins=True, sha='0' * 64)
        rc, out = serve(t, '-VerifyOnly')
        want(rc != 0 and f'sha256 {good},' in out and 'says ' + '0' * 64 in out
             and not os.path.exists(os.path.join(t, 'logs', 'model-verify.json')),
             'serve: a GGUF hash mismatch must refuse with both hashes, no marker', rc, out)
    with tempfile.TemporaryDirectory() as tmp:  # wrong size
        t = serve_tree(tmp, root, fake_pins=True, size=len(GGUF) + 1)
        rc, out = serve(t, '-VerifyOnly')
        want(rc != 0 and f'is {len(GGUF)} bytes' in out,
             'serve: a GGUF size mismatch must refuse', rc, out)
    with tempfile.TemporaryDirectory() as tmp:  # not in the manifest; -SkipModelVerify
        t = serve_tree(tmp, root, fake_pins=True, entry=False)
        rc, out = serve(t, '-VerifyOnly')
        want(rc == 0 and 'WARNING no entry for' in out,
             'serve: an unlisted GGUF must warn and go on', rc, out)
        t2 = serve_tree(os.path.join(tmp, 'b'), root, fake_pins=True, sha='0' * 64)
        rc, out = serve(t2, '-VerifyOnly', '-SkipModelVerify')
        want(rc == 0 and 'WARNING model hash check skipped (-SkipModelVerify)' in out,
             'serve: -SkipModelVerify must skip and log', rc, out)

    # S-O2: the extracted Test-ModelHash, called twice in one process with the file
    # changed between (same size and mtime): the second call takes the marker, no hash
    sp = os.path.join(root, 'scripts', 'serve.ps1')
    with open(sp, encoding='utf-8') as f:
        text = f.read()
    with tempfile.TemporaryDirectory() as tmp:
        t = serve_tree(tmp, root)
        g = q(os.path.join(t, 'models', 'test', 'fake.gguf'))
        mk = os.path.join(t, 'logs', 'model-verify.json')
        call = (f"Test-ModelHash {g} {q(os.path.join(t, 'models', 'test-manifest.json'))} "
                f"{q(t)} {q(mk)}")
        rc, out = probe(sp, 'Test-ModelHash',
                        f"$a = {call}; $i = Get-Item -LiteralPath {g}; $w = $i.LastWriteTimeUtc; "
                        f"$b = [IO.File]::ReadAllBytes({g}); $b[0] = 88; "
                        f"[IO.File]::WriteAllBytes({g}, $b); $i.LastWriteTimeUtc = $w; "
                        f"$c = {call}; 'FIRST=' + $a[0]; 'SECOND=' + $c[0]")
        want('FIRST=ok' in out and 'SECOND=marker' in out,
             'Test-ModelHash: a valid marker must skip the hash', rc, out)
    with tempfile.TemporaryDirectory() as tmp:  # boot time unreadable: hash, no marker
        t = serve_tree(tmp, root)
        mk = os.path.join(t, 'logs', 'model-verify.json')
        call = (f"Test-ModelHash {q(os.path.join(t, 'models', 'test', 'fake.gguf'))} "
                f"{q(os.path.join(t, 'models', 'test-manifest.json'))} {q(t)} {q(mk)}")
        rc, out = probe(sp, 'Test-ModelHash',
                        "function Get-CimInstance { throw 'CIM unavailable' }; "
                        f"$a = {call}; $c = {call}; 'FIRST=' + $a[0]; 'SECOND=' + $c[0]; $c[1]")
        want('FIRST=ok' in out and 'SECOND=ok' in out and 'no marker written' in out
             and not os.path.exists(mk),
             'Test-ModelHash: an unreadable boot time must hash every time, no marker', rc, out)
    loop = text.find('while ($true) {')
    pat = r'Confirm-Check \{ Test-(ModelHash|ServerBinary) '
    calls = [m.start() for m in re.finditer(pat, text)]
    check(len(calls) == 2 and loop > 0 and all(c < loop for c in calls),
          'serve.ps1: the binary and model checks must run once, before the restart loop')
    # W2: a dry run never takes the port mutex
    seg = text[text.find('$dryRun = '):text.find('$listener = ')]
    gate = seg.find('if (-not $dryRun) {')
    check(0 <= gate < seg.find('WaitOne(0)') and seg.count('WaitOne(') == 1,
          'serve.ps1: WaitOne must run only under if (-not $dryRun)')
    # W3: the stop request is deleted once, before the checks; none after the key write
    key = text.find('WriteAllText($keyFile')
    dels = [m.start() for m in re.finditer(r'Remove-Item -LiteralPath \$stopFile', text)]
    check(key > 0 and calls and len(dels) == 1 and dels[0] < calls[0] < key,
          'serve.ps1: the stop file must be deleted only before the checks, never after the key')
    # M13: -Web clears LLAMA_ARG_LOG_VERBOSITY, a run without -Web keeps it
    seg = text[text.find('$envOverrides = @('):text.find('if ($cleared)')]
    r = subprocess.run(['pwsh', '-NoProfile', '-NonInteractive', '-Command',
                        "$env:LLAMA_ARG_LOG_VERBOSITY = '5'; $Web = $true; " + seg
                        + "; 'WEB=' + (Test-Path Env:LLAMA_ARG_LOG_VERBOSITY); "
                        "$env:LLAMA_ARG_LOG_VERBOSITY = '5'; $Web = $false; " + seg
                        + "; 'NOWEB=' + (Test-Path Env:LLAMA_ARG_LOG_VERBOSITY)"],
                       capture_output=True, text=True, timeout=60)
    want('WEB=False' in r.stdout and 'NOWEB=True' in r.stdout,
         'serve -Web: LLAMA_ARG_LOG_VERBOSITY must be cleared', r.returncode, r.stdout + r.stderr)
    # W4: dry runs leave -LogFile alone (no rotation, no append); -PrintArgs writes nothing
    with tempfile.TemporaryDirectory() as tmp:
        t = serve_tree(tmp, root, fake_pins=True)
        log = os.path.join(tmp, 'big.log')
        size = 50 * 2 ** 20 + 1
        with open(log, 'wb') as f:
            f.truncate(size)

        def untouched():
            return (os.path.isfile(log) and os.path.getsize(log) == size
                    and not os.path.exists(log + '.1'))
        rc, out = serve(t, '-VerifyOnly', '-LogFile', log)
        want(rc == 0 and 'binaries match' in out and untouched(),
             'serve -VerifyOnly: -LogFile must not be rotated or appended', rc, out)
        shutil.rmtree(os.path.join(t, 'logs'))
        rc, out = serve(t, '-PrintArgs', '-LogFile', log)
        want(rc == 0 and untouched() and not os.path.exists(os.path.join(t, 'logs')),
             'serve -PrintArgs: must write nothing', rc, out)
    # W6: a check that throws refuses through -LogFile (a real run: refused before any start)
    with tempfile.TemporaryDirectory() as tmp:
        t = serve_tree(tmp, root, fake_pins=True)
        with open(os.path.join(t, 'models', 'test-manifest.json'), 'w') as f:
            f.write('{ not json')
        log = os.path.join(t, 'logs', 'serve.log')
        rc, out = serve(t, '-LogFile', log)
        with open(log, encoding='utf-8-sig') as f:
            logged = f.read()
        want(rc != 0 and 'refusing to start: check failed: ' in logged, 'serve: a check that '
             'throws must refuse through -LogFile', rc, out + logged)
        no_key(t, 'a refused serve')
    # W3: a stop request written while the model is hashed stops the start
    with tempfile.TemporaryDirectory() as tmp:
        t = serve_tree(tmp, root, fake_pins=True)
        n = 1 << 30  # about 0.5 s or more of hashing: the window for the stop request
        with open(os.path.join(t, 'models', 'test', 'fake.gguf'), 'wb') as f:
            f.truncate(n)
        h, zero = hashlib.sha256(), bytes(1 << 24)
        for _ in range(n >> 24):
            h.update(zero)
        with open(os.path.join(t, 'models', 'test-manifest.json'), 'w') as f:
            json.dump({'files': [{'path': 'models/test/fake.gguf', 'size': n,
                                  'sha256': h.hexdigest()}]}, f)
        port = free_port()
        log = os.path.join(t, 'logs', 'serve.log')
        stop = os.path.join(t, 'logs', f'.stop-requested-{port}')
        p = subprocess.Popen(['pwsh', '-NoProfile', '-NonInteractive', '-File',
                              os.path.join(t, 'scripts', 'serve.ps1'), '-Port', str(port),
                              '-Model', 'models/test/fake.gguf',
                              '-ModelManifest', 'models/test-manifest.json', '-LogFile', log],
                             stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        seen = ''
        for _ in range(3000):
            if p.poll() is not None:
                break
            if os.path.exists(log):
                with open(log, encoding='utf-8-sig') as f:
                    seen = f.read()
                if 'binaries match' in seen:
                    with open(stop, 'w') as f:
                        f.write('[stop.ps1] stop requested during the checks\n')
                    break
            time.sleep(0.01)
        try:
            out = p.communicate(timeout=120)[0]
        except subprocess.TimeoutExpired:
            p.kill()
            out = p.communicate()[0] + ' (timed out, killed)'
        with open(log, encoding='utf-8-sig') as f:
            logged = f.read()
        want(p.returncode == 0 and 'model sha256 matches' in logged
             and 'not starting: [stop.ps1] stop requested during the checks' in logged
             and 'llama-server.exe -m ' not in logged,
             'serve: a stop request during the checks must stop the start', p.returncode,
             out + logged)
        no_key(t, 'a serve stopped during the checks')

    # S-L1: -Web passes -lv 3 and refuses a louder log
    with tempfile.TemporaryDirectory() as tmp:
        t = serve_tree(tmp, root)
        rc, out = serve(t, '-Web', '-PrintArgs')
        line = next((ln for ln in out.splitlines() if 'llama-server.exe -m ' in ln), '')
        want(rc == 0 and ' -lv 3' in line and line.count(' -lv ') == 1,
             'serve -Web: the args must hold -lv 3', rc, out)
        no_key(t, 'serve -PrintArgs')
        rc, out = serve(t, '-PrintArgs')
        want(rc == 0 and 'llama-server.exe -m ' in out and ' -lv ' not in out,
             'serve: no -lv without -Web', rc, out)
        rc, out = serve(t, '-PrintArgs', '-ExtraArgLine', '-lv 4')
        want(rc == 0 and ' -lv 4' in out, 'serve: -lv 4 stays allowed without -Web', rc, out)
        rc, out = serve(t, '-Web', '-PrintArgs', '-ExtraArgLine', '-lv 2')
        want(rc == 0 and ' -lv 3 ' in out and out.rstrip().endswith('-lv 2'),
             'serve -Web: -lv 2 allowed', rc, out)
        for loud in ('-lv 4', '-lv', '-lv x', '--temp 0.7 -v', '--temp 0.7 --verbose',
                     '--log-verbose', '--verbosity=5', '--log-verbosity 9', '--temp 0.7 -lv 5'):
            rc, out = serve(t, '-Web', '-PrintArgs', '-ExtraArgLine', loud)
            want(rc != 0 and '-Web keeps the server log at -lv 3 or lower' in out,
                 f'serve -Web: {loud!r} must be refused', rc, out)
        r = subprocess.run(['pwsh', '-NoProfile', '-NonInteractive', '-Command',
                            f"& {q(os.path.join(t, 'scripts', 'serve.ps1'))} -Port {free_port()} "
                            "-Model models/test/fake.gguf -Web -PrintArgs "
                            "-ExtraArgs '--temp','0.7','-lv','5'"],
                           capture_output=True, text=True, timeout=60)
        want(r.returncode != 0 and '-Web keeps the server log' in r.stdout + r.stderr,
             'serve -Web: -ExtraArgs -lv 5 must be refused', r.returncode, r.stdout + r.stderr)

    # The patched chat template is applied under the two Qwen3.8-27B folders only
    with tempfile.TemporaryDirectory() as tmp:
        t = serve_tree(tmp, root)
        os.makedirs(os.path.join(t, 'config', 'chat-templates'))
        open(os.path.join(t, 'config', 'chat-templates', 'qwen3.8-27b.jinja'), 'w').close()
        for d, tpl in (('qwen3.8-27b-gsq-rco', True), ('qwen3.8-27b-uncensored', True),
                       ('gpt-oss-20b', False)):
            os.makedirs(os.path.join(t, 'models', d))
            open(os.path.join(t, 'models', d, 'x.gguf'), 'w').close()
            rc, out = pwsh_file(os.path.join(t, 'scripts', 'serve.ps1'), '-Port', str(free_port()),
                                '-Model', f'models\\{d}\\x.gguf', '-PrintArgs')
            has = '--chat-template-file ' in out and 'qwen3.8-27b.jinja' in out
            want(rc == 0 and has == tpl, f'serve -PrintArgs: the template must '
                 f'{"" if tpl else "not "}apply under models\\{d}', rc, out)

    # KV and MTP rules (ruling 2026-11-08 22:27): q4_0 KV for the OrcaRouter file (the
    # default until the Qwen4 trial of 2026-12-05) and the fallback file, q8_0 for any
    # other -Model; MTP for the fallback only, at -Ctx 65536
    with open(os.path.join(root, 'scripts', 'serve.ps1'), encoding='utf-8') as f:
        src = f.read()
    dflt = re.search(r"\[string\]\$Model\s*=\s*'([^']+)'", src)
    fb = re.search(r"\$fallbackModel\s*=\s*\[IO\.Path\]::GetFullPath\('([^']+)'", src)
    orca = re.search(r"\$orcaModel\s*=\s*\[IO\.Path\]::GetFullPath\('([^']+)'", src)
    check(bool(dflt and fb and orca) and len({dflt and dflt.group(1), fb and fb.group(1),
                                               orca and orca.group(1)}) == 3,
          f'serve.ps1: -Model default {dflt and dflt.group(1)}, $orcaModel '
          f'{orca and orca.group(1)} and $fallbackModel {fb and fb.group(1)} must exist and differ')
    if dflt and fb and orca:
        with tempfile.TemporaryDirectory() as tmp:
            t = serve_tree(tmp, root)
            os.makedirs(os.path.join(t, 'config', 'chat-templates'))
            open(os.path.join(t, 'config', 'chat-templates', 'qwen3.8-27b.jinja'), 'w').close()
            other = 'models\\qwen3.8-27b-uncensored\\Qwen3.8-27B-Uncensored-IQ2_XXS.gguf'
            for p in (orca.group(1), fb.group(1), other):
                os.makedirs(os.path.join(t, os.path.dirname(p)), exist_ok=True)
                open(os.path.join(t, p), 'w').close()
            mtp = ' --spec-type draft-mtp --spec-draft-n-max 2'
            fbm = ['-Model', fb.group(1)]
            om = ['-Model', orca.group(1)]
            for what, extra, kv, has_mtp, need in (
                    ('OrcaRouter at -Ctx 65536', om + ['-Ctx', '65536'], 'q4_0', False, ''),
                    ('OrcaRouter at the default -Ctx', om, 'q4_0', False, ''),
                    ('fallback at -Ctx 65536', fbm + ['-Ctx', '65536'], 'q4_0', True, ''),
                    ('fallback at the default -Ctx', fbm, 'q4_0', False, ''),
                    ('fallback at -Ctx 65536 -NoMtp', fbm + ['-Ctx', '65536', '-NoMtp'], 'q4_0', False, ''),
                    ('fallback at -Ctx 65536 -KvType q8_0', fbm + ['-Ctx', '65536', '-KvType', 'q8_0'],
                     'q8_0', True, ''),
                    ('fallback at an explicit -Ctx 131072', fbm + ['-Ctx', '131072'], 'q4_0', False,
                     'MTP skipped'),
                    ('another gguf', ['-Model', other], 'q8_0', False, ''),
                    ('another gguf at -Ctx 65536', ['-Model', other, '-Ctx', '65536'], 'q8_0', False, '')):
                rc, out = pwsh_file(os.path.join(t, 'scripts', 'serve.ps1'), '-Port', str(free_port()),
                                    *extra, '-PrintArgs')
                line = next((ln for ln in out.splitlines() if 'llama-server.exe -m ' in ln), '')
                want(rc == 0 and f' -ctk {kv} -ctv {kv} ' in line and (mtp in line) == has_mtp
                     and need in out,
                     f'serve -PrintArgs, {what}: want {kv} KV and {"" if has_mtp else "no "}MTP'
                     f'{" and " + repr(need) if need else ""}', rc, out)

    # The launch lines, whole: the no-argument default (AtomicChat since 2026-12-07, from
    # bin\b13001 with the qwen4 template and --lazy-mode on), the stock shard 1 as -Model
    # (the named fallback) exactly as the no-argument line before 2026-12-07 and, with
    # -Model and no -BinDir, the OrcaRouter and fallback lines exactly as before Qwen4
    stock = 'models\\qwen4-35b-a3b\\UD-IQ2_XS\\Qwen4-35B-A3B-UD-IQ2_XS-00001-of-00002.gguf'
    check(dflt is not None and dflt.group(1) != stock,
          'serve.ps1: the -Model default must not be the stock shard (the named fallback)')
    if dflt and fb and orca:
        with tempfile.TemporaryDirectory() as tmp:
            t = serve_tree(tmp, root)
            os.makedirs(os.path.join(t, 'config', 'chat-templates'))
            for n in ('qwen3.8-27b.jinja', 'qwen4-35b-a3b.jinja'):
                open(os.path.join(t, 'config', 'chat-templates', n), 'w').close()
            os.makedirs(os.path.join(t, 'bin', 'b13001'))
            open(os.path.join(t, 'bin', 'b13001', 'llama-server.exe'), 'w').close()
            for p in (dflt.group(1), stock, orca.group(1), fb.group(1)):
                os.makedirs(os.path.join(t, os.path.dirname(p)), exist_ok=True)
                open(os.path.join(t, p), 'w').close()
            old_exe = os.path.join(t, 'scripts', '..', 'bin', 'llama-server.exe')
            exe4 = os.path.join(t, 'bin', 'b13001', 'llama-server.exe')
            for what, model, extra, tail, exe, tpl in (
                    ('no-argument default (AtomicChat)', dflt.group(1), [], ' --lazy-mode on', exe4,
                     'qwen4-35b-a3b.jinja'),
                    ('stock fallback (the default 2026-12-05 to 12-07)', stock, ['-Model', stock], '',
                     exe4, 'qwen4-35b-a3b.jinja'),
                    ('OrcaRouter (default before the trial)', orca.group(1),
                     ['-Model', orca.group(1)], '', old_exe, 'qwen3.8-27b.jinja'),
                    ('fallback', fb.group(1), ['-Model', fb.group(1)], '', old_exe, 'qwen3.8-27b.jinja'),
                    ('fallback at -Ctx 65536', fb.group(1), ['-Model', fb.group(1), '-Ctx', '65536'],
                     ' --spec-type draft-mtp --spec-draft-n-max 2', old_exe, 'qwen3.8-27b.jinja')):
                port = free_port()
                ctx = '65536' if '65536' in extra else '131072'
                want_line = (
                    f'{exe} -m {os.path.join(t, model)} -c {ctx} -fa on -ctk q4_0 -ctv q4_0 -np 1 '
                    '--alias local --temp 0.6 --top-p 0.95 --top-k 20 --reasoning-format auto '
                    f'--reasoning off --api-key-file {os.path.join(t, "logs", "api-key")} --no-webui '
                    f'--metrics --host 127.0.0.1 --port {port} --no-mmproj --chat-template-file '
                    f'{os.path.join(t, "config", "chat-templates", tpl)}{tail}')
                rc, out = pwsh_file(os.path.join(t, 'scripts', 'serve.ps1'), '-Port', str(port),
                                    *extra, '-PrintArgs')
                want(rc == 0 and out.strip() == want_line,
                     f'serve -PrintArgs, {what}: the launch line changed; want {want_line}', rc, out)

    # Qwen4 (prepared 2026-12-05): a local file in a folder models\qwen4-35b-a3b* gets q4_0
    # KV, the qwen4 template and no MTP; only the folder counts, not the file name
    tpl4 = os.path.join(root, 'config', 'chat-templates', 'qwen4-35b-a3b.jinja')
    check(os.path.isfile(tpl4), 'config/chat-templates/qwen4-35b-a3b.jinja missing')
    if os.path.isfile(tpl4):
        with open(tpl4, 'rb') as f:
            raw = f.read()
        check(b'\r' not in raw and raw.isascii() and raw.count(b'raise_exception(') > 0
              and b'enable_thinking=false with reasoning_effort=' not in raw.split(b'-#}', 1)[1]
              and raw.count(b"{#- lis patch: enable_thinking=false wins over a request's "
                            b"reasoning_effort -#}") == 1,
              'qwen4-35b-a3b.jinja: LF, ASCII, the one raise replaced by the lis patch comment')
    q4 = 'models\\qwen4-35b-a3b\\UD-IQ2_XS\\Qwen4-35B-A3B-UD-IQ2_XS-00001-of-00002.gguf'
    q4b = 'models\\qwen4-35b-a3b-abliterated\\any-name.gguf'
    q4file = 'models\\test\\qwen4-35b-a3b.gguf'
    with tempfile.TemporaryDirectory() as tmp:
        t = serve_tree(tmp, root)
        os.makedirs(os.path.join(t, 'config', 'chat-templates'))
        for n in ('qwen3.8-27b.jinja', 'qwen4-35b-a3b.jinja', 'other.jinja'):
            open(os.path.join(t, 'config', 'chat-templates', n), 'w').close()
        os.makedirs(os.path.join(t, 'bin', 'b13001'))
        open(os.path.join(t, 'bin', 'b13001', 'llama-server.exe'), 'w').close()
        for p in (q4, q4b, q4file):
            os.makedirs(os.path.join(t, os.path.dirname(p)), exist_ok=True)
            open(os.path.join(t, p), 'w').close()
        mtp = ' --spec-type draft-mtp --spec-draft-n-max 2'
        # The -BinDir default (trial of 2026-12-05): Qwen4 runs from bin\b13001 unless
        # -BinDir is passed; any other model from bin\ as before
        exe4 = os.path.join(t, 'bin', 'b13001', 'llama-server.exe')
        exe0 = os.path.join(t, 'scripts', '..', 'bin', 'llama-server.exe')
        for what, extra, kv, tpl, exe in (
                ('stock shard 1', ['-Model', q4], 'q4_0', 'qwen4-35b-a3b.jinja', exe4),
                ('stock shard 1 at -Ctx 65536', ['-Model', q4, '-Ctx', '65536'], 'q4_0',
                 'qwen4-35b-a3b.jinja', exe4),
                ('another qwen4-35b-a3b* folder', ['-Model', q4b], 'q4_0', 'qwen4-35b-a3b.jinja', exe4),
                ('-KvType q8_0', ['-Model', q4, '-KvType', 'q8_0'], 'q8_0', 'qwen4-35b-a3b.jinja', exe4),
                ('an explicit template', ['-Model', q4, '-ChatTemplateFile',
                                          'config\\chat-templates\\other.jinja'], 'q4_0', 'other.jinja',
                 exe4),
                ('-BinDir bin', ['-Model', q4, '-BinDir', 'bin'], 'q4_0', 'qwen4-35b-a3b.jinja',
                 os.path.join(t, 'bin', 'llama-server.exe')),
                ('a file named qwen4 outside such a folder', ['-Model', q4file], 'q8_0', None, exe0)):
            rc, out = pwsh_file(os.path.join(t, 'scripts', 'serve.ps1'), '-Port', str(free_port()),
                                *extra, '-PrintArgs')
            line = next((ln for ln in out.splitlines() if 'llama-server.exe -m ' in ln), '')
            has_tpl = (line.count('--chat-template-file ') == 1 and line.endswith(tpl)) if tpl \
                else '--chat-template-file' not in line
            want(rc == 0 and f' -ctk {kv} -ctv {kv} ' in line and has_tpl and mtp not in line
                 and line.startswith(exe + ' -m '),
                 f'serve -PrintArgs, Qwen4 {what}: want {kv} KV, template {tpl}, no MTP, {exe}', rc, out)

    # Qwen4 needs llama.cpp b13001+: an older or unknown release refuses before the model
    # hash; -BinDir serves from a b13001 folder beside bin\, which is still checked
    def qwen4_tree(tmp, tag, pin_releases=('b11868',)):
        t = serve_tree(tmp, root, tag=tag, fake_pins=True, pin_releases=pin_releases)
        os.makedirs(os.path.join(t, 'config', 'chat-templates'))
        open(os.path.join(t, 'config', 'chat-templates', 'qwen4-35b-a3b.jinja'), 'w').close()
        open(os.path.join(t, 'config', 'chat-templates', 'qwen3.8-27b.jinja'), 'w').close()
        os.makedirs(os.path.join(t, os.path.dirname(q4)))
        open(os.path.join(t, q4), 'w').close()
        return t

    def serve4(t, *extra):
        return pwsh_file(os.path.join(t, 'scripts', 'serve.ps1'), '-Port', str(free_port()),
                         '-Model', q4, '-ModelManifest', 'models/test-manifest.json', *extra)
    # an unpinned tag runs on an unpinned exe here: on a pinned one it refuses (W2, below).
    # Since the trial of 2026-12-05 Qwen4 reaches bin\ only with -BinDir bin.
    for what, tag, rels in (('tag b11868', 'b11868', ('b11868',)),
                            ('no tag, exe pinned for b11868', None, ('b11868',)),
                            ('tag test-stub', 'test-stub', ()), ('tag b13000', 'b13000', ())):
        with tempfile.TemporaryDirectory() as tmp:
            t = qwen4_tree(tmp, tag, pin_releases=rels)
            rc, out = serve4(t, '-VerifyOnly', '-BinDir', 'bin')
            rel = tag or 'b11868'
            want(rc != 0 and 'needs llama.cpp b13001 or later' in out and f'release {rel}.' in out
                 and 'model sha256' not in out and 'no entry for' not in out,
                 f'serve -VerifyOnly -BinDir bin, Qwen4 on {what}: must refuse before the model '
                 'check', rc, out)
            rc, out = serve(t, '-VerifyOnly')
            want(rc == 0 and 'b13001' not in out,
                 f'serve -VerifyOnly, another model on {what}: no engine refusal', rc, out)
            rc, out = serve4(t, '-VerifyOnly')
            want(rc != 0 and 'llama-server.exe not found in ' + os.path.join(t, 'bin', 'b13001') in out,
                 f'serve -VerifyOnly, Qwen4 without -BinDir on {what}: must look in bin\\b13001 only',
                 rc, out)
    with tempfile.TemporaryDirectory() as tmp:
        t = qwen4_tree(tmp, 'b11868', pin_releases=('b11868', 'b13001'))
        alt = os.path.join(t, 'bin', 'b13001')
        os.makedirs(alt)
        for name, data in FAKES.items():
            with open(os.path.join(alt, name), 'wb') as f:
                f.write(data)
        with open(os.path.join(alt, 'llama-release.txt'), 'w') as f:
            f.write('b13001\n')
        rc, out = serve4(t, '-VerifyOnly', '-BinDir', 'bin\\b13001')
        want(rc == 0 and 'binaries match the b13001 pins' in out and 'WARNING no entry for' in out,
             'serve -VerifyOnly -BinDir bin\\b13001, Qwen4: must pass on b13001', rc, out)
        rc, out = serve4(t, '-VerifyOnly')
        want(rc == 0 and 'binaries match the b13001 pins' in out,
             'serve -VerifyOnly, Qwen4 without -BinDir: must default to bin\\b13001 and pass', rc, out)
        rc, out = serve4(t, '-VerifyOnly', '-BinDir', 'bin')
        want(rc != 0 and 'needs llama.cpp b13001 or later' in out,
             'serve -VerifyOnly -BinDir bin, Qwen4: bin\\ is b11868, must refuse', rc, out)
        rc, out = serve(t, '-VerifyOnly')
        want(rc == 0 and 'binaries match the b11868 pins' in out,
             'serve -VerifyOnly, no -BinDir: bin\\ must still be checked', rc, out)
        for extra in (('-BinDir', 'bin\\b13001'), ()):
            rc, out = serve4(t, '-PrintArgs', *extra)
            want(rc == 0 and out.startswith(os.path.join(alt, 'llama-server.exe') + ' -m '),
                 f'serve -PrintArgs {extra}, Qwen4: the exe must come from bin\\b13001', rc, out)
        with open(os.path.join(alt, 'llama-server-impl.dll'), 'ab') as f:
            f.write(b'x')
        for extra in (('-BinDir', 'bin\\b13001'), ()):
            rc, out = serve4(t, '-VerifyOnly', *extra)
            want(rc != 0 and 'llama-server-impl.dll sha256' in out and 'pinned for b13001' in out,
                 f'serve -VerifyOnly {extra}, Qwen4: a b13001 dll mismatch must refuse', rc, out)
        rc, out = serve4(t, '-PrintArgs', '-BinDir', 'bin\\nowhere')
        want(rc != 0 and 'llama-server.exe not found in' in out and 'nowhere' in out,
             'serve -BinDir: a folder without llama-server.exe must throw', rc, out)

    # W2: a tag with no pin on an exe pinned for another release refuses (a hand-written
    # b99999 on b11868 binaries must not let Qwen4 start on b11868)
    with tempfile.TemporaryDirectory() as tmp:
        t = qwen4_tree(tmp, 'b99999')
        for what, run in (('Qwen4 -BinDir bin', lambda t, *a: serve4(t, *a, '-BinDir', 'bin')),
                          ('another model', serve)):
            rc, out = run(t, '-VerifyOnly')
            want(rc != 0 and 'says release b99999' in out and 'pinned for b11868' in out
                 and 'tag and binary disagree' in out,
                 f'serve -VerifyOnly, {what}, tag b99999 on the b11868 exe: must refuse', rc, out)
    # W3: -BinDir takes pinned releases only (without it an unpinned release still warns,
    # S-O1 above); N2: its refusals name that folder's llama-release.txt
    with tempfile.TemporaryDirectory() as tmp:
        t = qwen4_tree(tmp, None, pin_releases=())
        alt = os.path.join(t, 'bin', 'b13001')
        os.makedirs(alt)
        for name, data in FAKES.items():
            with open(os.path.join(alt, name), 'wb') as f:
                f.write(data)
        with open(os.path.join(alt, 'llama-release.txt'), 'w') as f:
            f.write('b99999\n')
        for what, run in (('Qwen4', serve4), ('another model', serve)):
            rc, out = run(t, '-VerifyOnly', '-BinDir', 'bin\\b13001')
            want(rc != 0 and 'no llama-server.exe pin for release b99999' in out
                 and '-BinDir takes pinned releases only' in out,
                 f'serve -VerifyOnly -BinDir, {what}: an unpinned release must refuse', rc, out)
        rc, out = serve4(t, '-VerifyOnly')  # the defaulted bin\b13001 is just as strict
        want(rc != 0 and 'no llama-server.exe pin for release b99999' in out
             and '-BinDir takes pinned releases only' in out,
             'serve -VerifyOnly, Qwen4 without -BinDir: an unpinned bin\\b13001 must refuse', rc, out)
        os.remove(os.path.join(alt, 'llama-release.txt'))
        rc, out = serve(t, '-VerifyOnly', '-BinDir', 'bin\\b13001')
        want(rc != 0 and 'matches no release pinned' in out
             and os.path.join(alt, 'llama-release.txt') + ' is absent;' in out,
             'serve -VerifyOnly -BinDir: the refusal must name that folder (N2)', rc, out)


def main():
    args = sys.argv[1:]
    full = '--full' in args
    root = args[args.index('--root') + 1] if '--root' in args else os.path.join(HERE, '..', '..')
    fails, n = 0, 0

    def check(ok, msg):
        nonlocal fails, n
        n += 1
        if not ok:
            fails += 1
            print('FAIL ' + msg)

    # models/manifest.json
    mpath = os.path.join(root, 'models', 'manifest.json')
    check(os.path.isfile(mpath), 'models/manifest.json missing')
    entries = []
    if os.path.isfile(mpath):
        raw = open(mpath, 'rb').read()
        check(b'\r' not in raw, 'manifest has CR line endings (LF expected)')
        entries = json.loads(raw.decode('utf-8'))['files']
    check(len(entries) >= 1, 'manifest lists no files')
    for e in entries:
        tag = e.get('path', '?')
        check(set(e) >= {'path', 'repo', 'revision', 'file', 'size', 'sha256'}, f'{tag}: missing keys')
        check(re.fullmatch(r'[0-9a-f]{64}', e.get('sha256', '')) is not None, f'{tag}: sha256 not 64 lowercase hex')
        check(re.fullmatch(r'[0-9a-f]{40}', e.get('revision', '')) is not None, f'{tag}: revision not a 40-hex commit')
        check(isinstance(e.get('size'), int) and e['size'] > 0, f'{tag}: size not a positive integer')
        check(tag.startswith('models/') and tag.endswith('/' + e.get('file', '')), f'{tag}: path/file disagree')
        p = os.path.join(root, tag)
        if not os.path.isfile(p):
            print(f'SKIP {tag}: not on disk')
            continue
        check(os.path.getsize(p) == e['size'], f'{tag}: size {os.path.getsize(p)} != manifest {e["size"]}')
        d, f = tag.split('/')[1], e['file']
        meta = os.path.join(root, 'models', d, '.cache', 'huggingface', 'download', f + '.metadata')
        if os.path.isfile(meta):  # hf download's record: line 1 commit, line 2 LFS sha256 etag
            lines = open(meta, encoding='utf-8').read().split()
            check(lines[:2] == [e['revision'], e['sha256']], f'{tag}: manifest differs from hf download metadata')
    defaults = [e for e in entries if e.get('default')]
    check(len(defaults) == 1, f'expected exactly one default entry, got {len(defaults)}')
    check(any(e['path'] == 'models/qwen4-35b-a3b/UD-IQ2_XS/Qwen4-35B-A3B-UD-IQ2_XS-00002-of-00002.gguf'
              for e in entries), 'shard 2 of the stock fallback must stay listed (-VerifyModels checks '
          'every shard)')
    serve = open(os.path.join(root, 'scripts', 'serve.ps1'), encoding='utf-8').read()
    m = re.search(r"\[string\]\$Model\s*=\s*'([^']+)'", serve)
    dm = re.search(r"\$defaultModel\s*=\s*\[IO\.Path\]::GetFullPath\('([^']+)'", serve)
    check(bool(m and dm) and dm.group(1) == m.group(1),
          f'serve.ps1 $defaultModel {dm and dm.group(1)} is not the -Model default {m and m.group(1)}')
    if defaults and m:
        check(defaults[0]['path'] == m.group(1).replace('\\', '/'),
              f'default entry {defaults[0]["path"]} is not serve.ps1 default {m.group(1)}')
        p = os.path.join(root, defaults[0]['path'])
        if full and os.path.isfile(p):
            check(sha256(p) == defaults[0]['sha256'], 'default GGUF sha256 differs from the manifest')

    # scripts/install.ps1 pins
    inst_path = os.path.join(root, 'scripts', 'install.ps1')
    inst = open(inst_path, encoding='utf-8').read()
    pins = dict(re.findall(r"'([\w.-]+\.zip)'\s*=\s*'([0-9a-f]{64})'", inst))
    check(re.search(r"\[string\]\$LlamaRelease = 'b11868'", inst) is not None,
          'install.ps1 -LlamaRelease must still default to b11868')
    for sub, name in (('', 'llama-b11868-bin-win-cuda-13.4-x64.zip'),
                      ('', 'cudart-llama-bin-win-cuda-13.4-x64.zip'),
                      ('b13001', 'llama-b13001-bin-win-cuda-13.5-x64.zip'),
                      ('b13001', 'cudart-llama-bin-win-cuda-13.5-x64.zip')):
        check(name in pins, f'install.ps1 has no pinned SHA256 for {name}')
        z = os.path.join(root, 'bin', sub, '.download', name)
        if name in pins and os.path.isfile(z):
            check(sha256(z) == pins[name], f'{name} on disk differs from the pin')
        elif name in pins:
            print(f'SKIP {name}: not on disk')
    check('$api256 -ne $pin256' in inst, 'install.ps1 does not require the API digest to equal the pin')
    r = subprocess.run(['pwsh', '-NoProfile', '-NonInteractive', '-File', inst_path, '-SkipVerify', '-WhatIf'],
                       capture_output=True, text=True, timeout=60)
    check(r.returncode != 0 and 'SkipVerifyAck' in (r.stdout + r.stderr),
          f'-SkipVerify without -SkipVerifyAck must throw (rc={r.returncode})')
    serve_checks(root, check)

    print(f'{n - fails}/{n} passed')
    return 1 if fails else 0


if __name__ == '__main__':
    sys.exit(main())
