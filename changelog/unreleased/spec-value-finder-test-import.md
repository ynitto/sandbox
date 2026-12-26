### spec-value-finder: テストがどこから集めても動くようにし、CI で回す

- テストが `comparer` などを conftest.py 経由でしか読み込めず、unittest で集めると 1 件も動かなかった。読み込み先の指定をテストファイル自身に移した。
- テストファイル名を `test_spec_value_finder.py` に変え、table-spec-extractor の `test_pipeline.py` と名前がぶつからないようにした。
- `.github/workflows/ci.yml` に spec-value-finder ジョブを足し、24 件を回す。
