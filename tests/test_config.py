"""Config validation (spec 3.1, 6 item 1): whole batch rejected, all errors listed at once, exit 1."""

from __future__ import annotations

import pytest

from monitor import cli
from monitor.loader import ConfigError, load_targets

from conftest import TARGET_COLUMNS, write_targets_csv


def row(sku="SKU-1", **kw):
    r = dict(sku_id=sku, name="Name", site_group="g", url="https://example.com/p/1", expected_currency="USD",
             price_selector=".price", stock_selector=".stock")
    r.update(kw)
    return r


def run_cli(tmp_path, cfg):
    out_root, state_dir = tmp_path / "runs", tmp_path / "state"
    rc = cli.main(["run", "--config", str(cfg), "--mode", "demo", "--out-root", str(out_root), "--state-dir", str(state_dir)])
    return rc, out_root


def test_valid_config_with_bom(tmp_path):
    cfg = write_targets_csv(tmp_path / "ok.csv", [row("A"), row("B", stock_selector="", expected_currency="gbp")], bom=True)
    targets = load_targets(cfg)
    assert [t.sku_id for t in targets] == ["A", "B"]
    assert targets[1].stock_selector is None and targets[1].expected_currency == "GBP"
    assert [t.row for t in targets] == [2, 3]


@pytest.mark.parametrize("dropped", ["sku_id", "name", "site_group", "url", "expected_currency", "price_selector"])
def test_missing_required_column(tmp_path, dropped, capsys):
    cols = [c for c in TARGET_COLUMNS if c != dropped]
    cfg = write_targets_csv(tmp_path / "c.csv", [row()], columns=cols)
    with pytest.raises(ConfigError) as ei:
        load_targets(cfg)
    assert any(dropped in e for e in ei.value.errors)
    rc, out_root = run_cli(tmp_path, cfg)
    assert rc == 1 and not out_root.exists()
    assert dropped in capsys.readouterr().err


def test_optional_stock_column_may_be_absent(tmp_path):
    cfg = write_targets_csv(tmp_path / "c.csv", [row()], columns=[c for c in TARGET_COLUMNS if c != "stock_selector"])
    assert load_targets(cfg)[0].stock_selector is None


def test_all_row_errors_listed_at_once(tmp_path, capsys):
    rows = [
        row("SKU-1"),  # line 2 ok
        row("SKU-2", name=""),  # line 3 missing value
        row("sku-1"),  # line 4 duplicate (case-insensitive) of line 2
        row("SKU-4", url="ftp://example.com/x"),  # line 5 bad scheme
        row("SKU-5", url="https://"),  # line 6 no host
        row("SKU-6", expected_currency="XYZ"),  # line 7 bad currency
        row("SKU-7", price_selector=""),  # line 8 missing value
        row("SKU-8"),  # line 9 ok
    ]
    cfg = write_targets_csv(tmp_path / "bad.csv", rows)
    with pytest.raises(ConfigError) as ei:
        load_targets(cfg)
    errs = ei.value.errors
    expected = {
        3: "missing value for name",
        4: "duplicate sku_id",
        5: "http or https",
        6: "no host",
        7: "XYZ",
        8: "missing value for price_selector",
    }
    for line, text in expected.items():
        assert any(e.startswith(f"line {line}:") and text in e for e in errs), (line, errs)
    assert not any(e.startswith(("line 2:", "line 9:")) for e in errs)
    assert "first seen on line 2" in next(e for e in errs if e.startswith("line 4:"))

    rc, out_root = run_cli(tmp_path, cfg)
    assert rc == 1 and not out_root.exists()  # whole batch rejected, nothing run
    err = capsys.readouterr().err
    for line in expected:
        assert f"line {line}:" in err


@pytest.mark.parametrize(
    "bad,needle",
    [
        (dict(url="javascript:alert(1)"), "http or https"),
        (dict(url="not a url"), "http or https"),
        (dict(expected_currency="US"), "currency"),
        (dict(expected_currency="usdx"), "currency"),
        (dict(site_group="  "), "missing value for site_group"),
    ],
)
def test_single_field_errors(tmp_path, bad, needle):
    cfg = write_targets_csv(tmp_path / "c.csv", [row(**bad)])
    with pytest.raises(ConfigError) as ei:
        load_targets(cfg)
    assert any(needle in e for e in ei.value.errors), ei.value.errors


def test_missing_config_file(tmp_path):
    rc, _ = run_cli(tmp_path, tmp_path / "nope.csv")
    assert rc == 1


# ------------------------------------------------------------------ review 2026-12-11 (spec 3.1)
def test_duplicate_header_rejected(tmp_path):
    header = "sku_id,name,site_group,url,expected_currency,price_selector,stock_selector,url\n"
    line = "SKU-1,Name,g,https://example.com/p/1,USD,.price,.stock,http://:8765/\n"
    cfg = tmp_path / "dup.csv"
    cfg.write_text(header + line, encoding="utf-8")
    with pytest.raises(ConfigError) as ei:
        load_targets(cfg)
    errs = ei.value.errors
    assert any("url" in e and e.startswith("line 1:") for e in errs), errs
    assert all(e.startswith("line 1:") for e in errs), errs  # header error only, rows not validated


@pytest.mark.parametrize(
    "url",
    [
        "http://:8765/",  # empty host
        "https://example.test:abc/",  # non-numeric port
        "https://example.test:0/",  # port out of 1-65535
        "https://example.test:70000/",
        "https://exa mple.test/p/1",  # space in host
        "https://example.test/p 1",  # whitespace anywhere in the URL
    ],
)
def test_invalid_url_forms(tmp_path, url):
    cfg = write_targets_csv(tmp_path / "c.csv", [row(url=url)])
    with pytest.raises(ConfigError) as ei:
        load_targets(cfg)
    assert any(e.startswith("line 2:") for e in ei.value.errors), ei.value.errors


@pytest.mark.parametrize(
    "url", ["https://example.test:443/p/1", "http://127.0.0.1:8765/supplier-a/p/101", "https://example.test/p?q=a%20b"]
)
def test_valid_url_forms(tmp_path, url):
    assert load_targets(write_targets_csv(tmp_path / "c.csv", [row(url=url)]))[0].url == url


@pytest.mark.parametrize("kind", ["dup-header", "bad-url", "bad-port", "space-host"])
def test_cli_config_failure_creates_nothing(tmp_path, kind, capsys):
    """Validation happens before run dir and lock: exit 1, no run dir, baseline bytes untouched."""
    out_root, state_dir = tmp_path / "runs", tmp_path / "state"
    state_dir.mkdir()
    baseline = state_dir / "baseline_demo.json"
    baseline.write_text('{"version": 1, "mode": "demo", "updated_at": "x", "entries": {}}', encoding="utf-8")
    before = baseline.read_bytes()
    cfg = tmp_path / "c.csv"
    if kind == "dup-header":
        cfg.write_text("sku_id,name,site_group,url,expected_currency,price_selector,url\nA,n,g,https://e.test/,USD,.p,https://e.test/\n", encoding="utf-8")
    else:
        url = {"bad-url": "http://:8765/", "bad-port": "https://example.test:abc/", "space-host": "https://exa mple.test/"}[kind]
        write_targets_csv(cfg, [row(url=url)])
    rc = cli.main(["run", "--config", str(cfg), "--mode", "demo", "--out-root", str(out_root), "--state-dir", str(state_dir)])
    assert rc == 1
    assert not out_root.exists()
    assert baseline.read_bytes() == before
    assert not (state_dir / "run_demo.lock").exists()  # lock not taken either
    assert "Traceback" not in capsys.readouterr().err
