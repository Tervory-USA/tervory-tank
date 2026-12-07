"""Tervor Lite and Core bases are pinned (founder, 7 Dec 2026: the bases are settled)."""
import re

import tervor_base


def test_lite_and_core_bases_are_pinned_to_exact_hub_commits():
    lite, core = tervor_base.QWEN3_4B, tervor_base.QWEN36_35B_A3B
    assert (lite.model, lite.revision) == ('Qwen/Qwen3-4B-Instruct-2507', 'cdbee75f17c01a7cc42f958dc650907174af0554')
    assert (core.model, core.revision) == ('Qwen/Qwen3.6-35B-A3B', '345d467b117d1fd5eda9b879a5988de9ae5f47a7')
    for base in (lite, core):
        assert re.fullmatch('[a-f0-9]{40}', base.revision) and base.licence == 'apache-2.0'
        assert re.fullmatch('[a-f0-9]{64}', base.config_sha256)
        assert re.fullmatch('[a-f0-9]{64}', base.first_shard_sha256)
        assert re.fullmatch('[a-f0-9]{40}', base.config_blob) and base.index_size > 0
    assert tervor_base.for_version('tervor-lite-1.2') is lite
    assert tervor_base.for_version('tervor-core-1.0') is core
    assert tervor_base.for_version('tervor-code-1.0') is tervor_base.QWEN38_27B
    assert tervor_base.for_version('tervor-max-1.0') is None
    # Lite and Core are never accepted as a Tervor Code base.
    assert tervor_base.by_model(lite.model) is None and tervor_base.by_model(core.model) is None
