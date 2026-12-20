from pypaw.remap import find_instance_references, rewrite_strings

SPEC = {
    "widgets": [
        {"server": "SalesDev", "mdx": "SELECT {} ON 0 FROM [Revenue]"},
        {"source": {"database": "salesdev", "cube": "Revenue"}},
        {"title": "SalesDevelopment report"},  # longer word: not a reference
    ],
    "SalesDev": {"note": "a key can hold the name too"},
}


def test_finds_whole_token_case_insensitive_in_values_and_keys():
    refs = find_instance_references(SPEC, ["SalesDev"])
    paths = sorted(r.path_str for r in refs)
    assert paths == ["$.<key:SalesDev>", "$.widgets[0].server", "$.widgets[1].source.database"]


def test_longest_name_wins():
    refs = find_instance_references({"a": "SalesDevArchive"}, ["SalesDev", "SalesDevArchive"])
    assert [r.instance for r in refs] == ["SalesDevArchive"]


def test_rewrite_strings_copies_and_rewrites_keys():
    out = rewrite_strings(SPEC, lambda s: s.replace("SalesDev", "SalesQal"))
    assert out["widgets"][0]["server"] == "SalesQal"
    assert "SalesQal" in out and "SalesDev" in SPEC


def test_fold_path_folds_indexes_and_generated_ids():
    from pypaw.remap import fold_path

    path = ("tm1", "sync", "values", "sheet_model0000019a2b3c4d5e_00000000", 3, "serverName")
    assert fold_path(path) == "$.tm1.sync.values.sheet_model<id>[*].serverName"
    uuid_key = "sheet_model3f2a9c1e-30cd-497f-8cdb-0a1b2c3d4e5f"
    assert fold_path(("sync", "values", uuid_key, 0, "serverName")) == "$.sync.values.sheet_model<id>[*].serverName"
    assert fold_path(("layout", "items", 0, "features", "PAContentLoader", "server")) == (
        "$.layout.items[*].features.PAContentLoader.server"
    )


def test_server_like_values_finds_server_keys_only():
    from pypaw.remap import server_like_values

    found = list(server_like_values(SPEC))
    assert [(p, v) for p, v in found] == [
        (("widgets", 0, "server"), "SalesDev"),
        (("widgets", 1, "source", "database"), "salesdev"),
    ]


NAMING_ENVS = {"UAT": "UAT", "DEV": "DEV", "QAL": "QAL", "PROD": ""}


def test_instance_naming_split_and_rename():
    from pypaw.remap import InstanceNaming

    naming = InstanceNaming(NAMING_ENVS)
    assert naming.split("SALESDEV") == ("SALES", "DEV")
    assert naming.split("SALES") == ("SALES", "PROD")
    assert naming.rename("SALESDEV", "QAL") == "SALESQAL"
    assert naming.rename("salesqal", "PROD") == "sales"
    assert naming.rename("SALES", "UAT") == "SALESUAT"


def test_instance_naming_exceptions():
    from pypaw.remap import InstanceNaming

    naming = InstanceNaming(NAMING_ENVS, {"LEGACY": {"DEV": "LEGACY_D", "PROD": "LEGACY"}})
    assert naming.rename("LEGACY_D", "PROD") == "LEGACY"
    assert naming.rename("LEGACY", "DEV") == "LEGACY_D"


def test_remap_instances_follows_the_conservative_rules():
    from pypaw.remap import InstanceNaming, remap_instances

    naming = InstanceNaming(NAMING_ENVS)
    spec = {
        "name": "SALESDEV dashboard",
        "tm1": {"sync": {"values": {"book": [{"serverName": "SALESDEV"}]}}},
        "w": {
            "server": "SALESDEV",
            "cube": "SALESDEV",  # a cube named like the instance: untouched
            "path": ["databases", "SALESDEV", "cubes", "SALESDEV"],  # only the item after "databases"
            "other": {"path": ["SALESDEV", "x"]},  # no marker: left alone
            "href": "/x/api/v1/Servers('SALESDEV')/Applications('A')/Folders('Export_SALESDEV_files')",
        },
    }
    new, changes, warnings = remap_instances(spec, lambda n: naming.rename(n, "QAL"), known=["SALESDEV"])
    assert new["w"]["server"] == "SALESQAL"
    assert new["tm1"]["sync"]["values"]["book"][0]["serverName"] == "SALESQAL"
    assert new["w"]["cube"] == "SALESDEV"
    assert new["w"]["path"] == ["databases", "SALESQAL", "cubes", "SALESDEV"]
    assert new["w"]["other"]["path"] == ["SALESDEV", "x"]
    assert new["w"]["href"] == "/x/api/v1/Servers('SALESQAL')/Applications('A')/Folders('Export_SALESDEV_files')"
    assert new["name"] == "SALESDEV dashboard"
    assert spec["w"]["server"] == "SALESDEV"  # input untouched
    assert len(changes) == 4
    assert sorted(w.path_str for w in warnings) == ["$.name", "$.w.cube", "$.w.other.path[0]", "$.w.path[3]"]
