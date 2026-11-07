# テスト実行時間の見直し: 未完了の記録

2026-11-08 のセッションは、依頼により `test_recording_pipeline` の修正までで打ち切った。
このファイルは、その時点で終えられていないことの記録である。完了の宣言ではない。

## 終わったこと

`tests/test_recording_pipeline.py` を 175 秒から約 7 秒にした(`--no-cov`、62 本、8 回連続合格)。

| 原因 | 実測 | 対応 |
| --- | --- | --- |
| 偽ステップごとに Python の子プロセスを起動し、polars を含む `replay` を import していた | 1 回約 0.7 秒、1 実行 32 ステップ | `Children.execute` を同一プロセスの偽物に置換。実際の起動は `test_workflow_parallel` が検査する |
| スケジューラが判断のたびに負荷を実測していた(`vm_stat` など) | 1 実行 76 回で 3.5 秒 | `run_selected` の `measure` に固定値を渡す |
| `ran[1:3]` の順序の検査が、子プロセスの遅さを前提にしていた | 高速化すると 12 回中 9 回失敗 | `SCHEDULE` の保証を直接検査する |

## 終わっていないこと

### 1. テスト内容の見直し(依頼の本体)

全体の短縮はほとんど終わっていない。全量は負荷により 455〜710 秒のままで、修正後の全量は未実行。
修正前の全テストファイル合計は 2924 秒で、上位 10 本が 45%、上位 20 本が 60%、上位 100 本が 88%を占める。

| ファイル | 全量時の秒 | 本数 | 分かっていること | 候補(未検証) |
| --- | --- | --- | --- | --- |
| `test_whole_technical_batch` | 260 | 84 | 準備だけで 1 本約 3.5 秒、実 FFmpeg の本物の `.mov` を毎回作る | フィクスチャの共有、実メディアは 1〜2 本に絞る |
| `test_measurement_digest_batch` | 148 | 60 | 実子プロセスの CLI で 1 本 5〜20 秒 | 実子プロセスは 1 本に絞り、残りは同一プロセスで実行 |
| `test_publication_proof_completion_run` | 140 | 74 | 未計測(計測を途中で停止) | 中身の確認から |
| `test_subtitle_session_interval_benchmark` | 125 | 41 | 未計測、同じ合成ケースを毎回作る | フィクスチャの共有、通常ゲートから外せるかの判断 |
| `test_fcp_native_delivery_pump` | 96 | 134 | 未計測 | 中身の確認から |
| `test_pipeline_supervisor` | 83 | 43 | `sleep` が 5 か所、`sys.executable` が 2 か所 | 実待ちの置換 |
| `test_subtitle_session_cleanup_wave` | 65 | 31 | 未計測 | 中身の確認から |
| `test_delivery_cut_audit` | 60 | 103 | 未計測 | 中身の確認から |
| `test_cover_mix_quality` | 55 | 11 | 未計測 | 合成音の長さの短縮 |

他に次の候補がある。

- **本番コードの import の重さ:** `replay.recording_caption_steps` は 0.8 秒で、そのうち `polars` が 0.2 秒、`voice_remux` 系が 0.4 秒かかる。子プロセスで `replay` を起動するテストは 62 ファイルあり、実際の CLI にも効く。
- **巨大なフィクスチャ:** `edits` を合成する 57〜63 MB のテスト(`test_real_recipe_pcm_comparison`、`test_full_plan_original_receipt`、`test_prewarm_*`、`test_exclusive_prewarm_*`、`test_resume_*`、`test_readonly_resource_receipt*`)と、134 MB の上限超過 JSON を実際に書くテスト(`test_artifact_stream_refuses_i*`、`test_disposition_over_domain_b*`、`test_semantic_completion_excee*`)。上限の検査そのものは落とさず、スパースファイルや定数の差し替えで済むかを確かめる。

**注意:** 高速化すると、遅さに依存していた検査が表に出る。今回の `ran[1:3]` がその例で、1 回の合格では見つからなかった。各修正は複数回実行して確かめる。

### 2. 並列時だけ失敗するテスト(原因未調査)

負荷が高い全量で失敗し、単独の再実行で通る。再実行分も実行時間を消費している。
対象: `test_delivery_caption_audit`、`test_whole_technical_batch`、`test_measurement_digest_batch`、`test_publication_proof_completion_run`、`test_retained_publication_recovery`、`test_retained_quiet_peaks`、`test_volume_resume`、`test_compressed_part_observation`、`test_fcp_measured_combine`、`test_source_clean_run`、`test_asr_adoption`。

保持方針の試行中の全量では、`test_compressed_part_observation`(`SystemExit: 1`)と `test_volume_resume`(`PermissionError`)が単独の再実行でも失敗した。設定を戻した後は単独で通るが、失敗の原因は特定していない。

### 3. 失敗した実行の容量の上限

`tmp_path_retention_policy = "failed"` は試して取り消した(コミットなし)。

- pytest がフィクスチャの片付け中に削除するため、`os.lstat` を差し替えたままのテストが `TypeError` になる。
- フォルダを消すと番号が再利用され、`FileExistsError` や `Observation output exists` になる。テスト単位で消す方法でも番号の再利用は避けられない。

そのため、既定の場所で失敗した実行は丸ごと残り、最新 4 件までは年齢によらず消えない。単一プロセスの全量が失敗すると 1 件で約 6 GB になる。`make check` はファイル単位で動くのでこの大きさにはならないが、素の `pytest` での上限は未解決。

### 4. `make check` の全体合格は未確認

修正前の全テスト実行(`replay.quality_check` の直接実行)は、641 ファイル合格、592.5 秒。その後の `make check` は通しで成功していない。

別セッションが編集中のファイルで途中の失敗があったが、この記録の時点では解消している(`ruff check .` は合格、`tests/test_caption_revision.py` は単独で 60 本合格)。これらは未追跡のままなので、通しの結果はそのセッションの作業に左右される。

修正後の確認は、変更したファイルの ruff、mypy、関連テストに限られる。per-file カバレッジは `recording_pipeline.py` 98%、`workflow_parallel.py` 99%(`test_workflow_parallel` と合わせた値)。全量での判定は未実施。

### 5. `--changed` の限界

実行時に組み立てるパス、組み立てた名前で起動するモジュール、リポジトリ外のツールは依存として見えない。権威は全量の実行で、子プロセス経由の依存は照合していない。

### 6. ユーザーの判断が必要なもの

`native/apple-pro-apps/Tests/ProAppsNativeTests/UILiveBackendTests.swift` は実アプリを起動する(`make check` の対象外)。「GUI アプリに依存したテストの排除」の指示に従って消すかどうかは未確認。

### 7. ディスク(保留)

依存が不明なため残したもの: `edits/work/uv-cache`、`edits/work/clef-local`、`clips-env-cache`、`mel-roformer-onnx`、`caption-render-switch/build`、`ocr-release-build-v1-native`、`clean-*` 19.3 GB、`web-viewer/proxies` 3.84 GB、`recordings` 28.5 GB、`transcribe-app` 19.7 GB、`edits/models` 46 GB、retirementHold の 16 件、実行中の録画 3 件。

### 8. カバー曲ハーネス(未検証)

[cover-song](cover-song.md) のハーネスは 1 曲でしか校正しておらず、新しい曲では未検証。

- 合格は耳の確認の代わりにならない。ハーネスの出力は耳で未確認で、`timing` は上限ちょうどの 60 ms(承認版は 45 ms)。「承認版の品質に自動で到達する」とは言えない。
- 実データで不合格例がない規則(合成データのみ): `peak`、`backing_top_loss`、`squeezed_sound`、`caption_early`、`caption_overlap`。
- `separate` と `analyze` はモックのみで検査している。
- 機械判定がないもの: 部屋鳴り、1 フレーズ内のリズム、二重の声、軽い声、クリップした低音。

### 9. カバー動画の最終確認(ユーザーの指示で中断)

最終動画は作業フォルダに実在する(1080×1920、20.04 秒、全フレームのデコード成功)。Stop hook の指摘を受けた再確認は途中で止めた。

- **確認済み:** Logic のバウンスは 98.000 秒で、指定の 0:00〜1:38 と一致する。設定上の歌い出しは元楽曲の 42.323 秒。8 秒と 14 秒のフレームで、歌詞が動画下に白文字、黒縁、影つきで出ている。
- **未確認:** 2 秒と 19 秒のフレームは取り出しただけで見ていない。他のフレームの字幕と音の同期は今回確かめていない。音はユーザーの耳でしか判定できない。
- **未確認:** 動画は 20.04 秒、元動画のコンテナは 20.11 秒で、約 0.07 秒の差の理由は調べていない。

## 再開の手順

1. 別セッションの変更が落ち着いたら全量を実行し、修正後の時間を測る。
2. `edits/work/quality-check/tests/<stem>/pytest.log` で秒数を集計し、上の表を更新する。
3. 上から順に `--durations` と `cProfile` で原因を測り、1 ファイルずつ直す。子プロセスを使うテストの共通の差し替えが、最も効く可能性が高い。
4. skip、カバレッジの低下、上限の検査の削除で短縮しない。
