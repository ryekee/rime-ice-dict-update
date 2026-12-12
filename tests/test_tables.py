import pytest

import rimeup as r


MIXED = "en_dicts/cn_en_flypy.txt"
EMOJI = "opencc/emoji.txt"
HEADER = "# Rime table\n#@/db_type\ttabledb\n"


def put(root, rel, text):
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


def test_only_runtime_tables_are_managed(tmp_path):
    for name in [*r.TEXT_TABLES, "opencc/emoji.json", "opencc/custom.txt", "en_dicts/cn_en_mine.txt",
                 "custom_phrase.txt", "custom_phrase_double.txt", "others/cn_en.txt", "symbols_v.yaml"]:
        put(tmp_path, name, "test")
    assert set(r.find_dict_files(tmp_path)) == r.TEXT_TABLES


def test_mixed_multiple_codes_reweight_deletion_and_upstream_addition():
    base = HEADER + "X光\tXgl\nX光\txgl\n旧\tjiu\n"
    local = HEADER + "X光\tXgl\t9\n旧\tjiu\n我的\two\n"
    up = HEADER + "X光\tXgl\t3\nX光\txgl\np进数\tpjbuu\n"
    expected = HEADER + "X光\tXgl\t9\np进数\tpjbuu\n我的\two\n"
    merged = r.merge_table(MIXED, up, local, base, "incremental")
    assert merged == expected
    assert r.merge_table(MIXED, up, merged, up, "incremental") == merged


def test_opencc_preserves_literal_tab_and_custom_mapping():
    special = "tab\ttab ⇥ \t\n"
    base = special + "水\t水 💧\n火\t火 🔥\n"
    local = special + "水\t水 🌊\n"
    up = special + "水\t水 💦\n火\t火 🔥\n雪\t雪 ❄️\n"
    assert r.merge_table(EMOJI, up, local, base, "incremental") == special + "水\t水 🌊\n雪\t雪 ❄️\n"


@pytest.mark.parametrize("rel,body", [
    (MIXED, "x\tcn\n# unexpected\n"), (MIXED, "x\tcn\tbad\n"), (MIXED, "x\t\n"),
    (EMOJI, "猫\t🐈\n猫\t🐱\n"), (EMOJI, "bad row"), (EMOJI, ""),
])
def test_malformed_upstream_never_overwrites(rel, body):
    with pytest.raises(r.ParseError):
        r.merge_table(rel, body, "a\ta\n", None, "overwrite")


def test_no_unverified_baseline_or_partial_batch(tmp_path):
    local, up, base = [tmp_path / name for name in ("local", "up", "base")]
    put(local, MIXED, "a\ta\n")
    put(up, MIXED, "a\ta\nb\tb\n")
    with pytest.raises(r.MissingBaselineError):
        r.prepare_update([MIXED], local, up, base, "incremental")
    assert not base.exists()
    assert (local / MIXED).read_text() == "a\ta\n"
    put(base, MIXED, "a\ta\n")
    writes, expected = r.prepare_update([MIXED], local, up, base, "incremental")
    r.apply_transaction(writes, expected, local, base, tmp_path / "backup")
    assert (tmp_path / "backup" / MIXED).read_text() == "a\ta\n"
    assert (local / MIXED).read_bytes() == (base / MIXED).read_bytes() == (up / MIXED).read_bytes()


def test_yaml_difference_ignores_only_comments_and_spacing(tmp_path):
    header = '---\nname: a\nversion: "1"\n...\n'
    name = "a.dict.yaml"
    local, up, base = [tmp_path / folder for folder in ("local", "up", "base")]
    put(local, name, header + "a\ta\t1\n")
    original = header + "# explanation\n\na\ta\t1\n"
    put(up, name, original)
    put(base, name, original)
    item, = r.discover_dicts(local, up)
    assert r._describe_difference(item, base)[2] == "相同"
    assert not r.prepare_update([name], local, up, base, "incremental")[0]["rime"]
    put(local, name, header + "a\ta\t2\n")
    assert r._describe_difference(item, base)[2] == "本地定制"
    put(up, name, original.replace("\t1", "\t3"))
    assert r._describe_difference(item, base)[2] == "有更新"
    assert r._merge_dictionary(original, header + "a\ta\t2\n", header + "a\ta\t2\n", "incremental") == original
