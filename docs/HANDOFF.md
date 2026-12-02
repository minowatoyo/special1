# 引き継ぎ（クラウドから、ローカルの VS Code へ。2026-11-15。2026-11-17 に更新）

これを読めば、これまでの経緯なしで、作業を続けられる。仕様の全記録は `docs/w5_protocol.md`、結果の要約は `docs/final_report.md`・`docs/w4_w5_status.md`（実行コマンド）。規則は、ルートの `CLAUDE.md`。

## 1. 目的と方針（利用者の決定）
- 日本株の、チャート分析・確率予測・選別の検証。**J-Quants Standard（直近10年）が唯一の正本**。他のデータは、文脈を補うだけで、検証・モデルに混ぜない。
- 生の表は、画面・報告・外部の LLM に出さない（集計だけ）。購入後の削除: `sh scripts/jquants/purge.sh --yes`。
- 単元未満株は使わない。想定資金 1,000 万円（ペーパートレードは 300 万円）。信用売りは、あまりしない方向。モデルの既定は、証拠なしに変えない。
- 進め方: 結果を見る前に、定義を `docs/w5_protocol.md` に固定 → 実装 → 合成データでテスト → 実行 → 出力（集計）を読む。確認期間は、1 つの族につき、1 度だけ。

## 2. データと実行環境（利用者の PC。Windows、PowerShell 5.1）
- 場所: `data/jquants/`（Git の対象外）。更新: `powershell -ExecutionPolicy Bypass -File scripts\update_and_record.ps1`（月に1回以上。キーは、実行時に聞く。`-AskKey`）。追加取得は、取得済みの日を飛ばす（数分）。
- **`.ps1` は、ASCII のみ**（日本語を入れると、PowerShell 5.1 で文字化けして、構文エラー）。
- キー: `JQUANTS_API_KEY`（環境変数）→ なければ `~/.jquants_key`。再発行したら、古いファイルを消す。
- 環境変数 `JQ_EXEC=open`: 買える日の判定の修正版（結果は `results/<名前>_execopen/`）。既定は、従来の判定。
- Python 3.11 以上。テスト: `cd 07_reference_code && python -m pytest tests -q`（全件、合成データ）。（2026-11-17: 286 通過。matplotlib==3.11.2 が必要）
- **Git の作者情報**: 名前は `kakip`（リポジトリ内で設定済み）。メールは、**未設定**（GitHub の「Keep my email addresses private」の `<ID>+<ユーザー名>@users.noreply.github.com` を使う予定）。設定後、`git config user.email "..."`。直前のコミット（25fc58e）の作者は、仮の「Claude」。プッシュ前なら、`git commit --amend --reset-author` で直せる。**プッシュは、全テストが通ってから**。

## 3. 結論の要約（約 200 件+追加の検証。確認期間まで通したもの）
- **買いで、確認期間まで残った形は、ほぼない**: チャート規則（約 100 検定）、パターン図鑑、探索マップ、個別株の弾力性、割安×財務の強さ、材料のない下げ、指数・業種の逆張り、除外フィルター（信用残・極端な動き）は、いずれも、確認できず。
- **残ったもの**: S2（配当の権利取り。窓の中 +1.4%。口座では、母集団を年 1〜2pt 上回る程度。確認期間で残ったのは段階 B）／**極端な動きの後の弱さ**（上げでも下げでも。ボラでは説明されない。売り側。順位予測の上位 15 から除いても、改善せず）／**ストップ高引けの貸借銘柄の信用売り**（売り残が軽い群で、1 件 +6%。実行には、貸借・逆日歩・規制の確認が要る。紙の上の記録中）。
- 順位予測（SEL-C1）: 順位を当てる力はある（順位相関 0.04〜0.06）が、100 株単位とコストで、ほぼ消える。
- 台帳（`data/jquants/ledger/`）: `trials.jsonl`（検証の試行・確認期間の読み）、`forward.jsonl`（順位予測）、`forward_s2.jsonl`、`forward_events.jsonl`（信用売りの候補・指数の状態）、`lens.jsonl`、`agents.jsonl`、`watchlist.jsonl`。**新しい行は、書いた時刻もハッシュに含む（hv=2）。古い行の時刻は、改ざんを検出できない。**

## 4. 前向きの記録（動いているもの）
| 記録 | コマンド（`update_and_record.ps1` に、まとめてある） |
|---|---|
| 順位予測 | `forward.py record/score/summary`。独立は 21 営業日あけて数える。12 期まで結論を出さない |
| S2 | `forward_s2.py record/score/summary`。買いの予定日の直前にも、記録し直す。12 か月まで |
| 信用売りの候補・指数 | `forward_events.py record/score/summary`。候補 30 件、指数 10 エピソードまで |
| TradingView AI Agent Lens | `lens_log.py add --kind packet/signal --clip`、`score`、`summary`。銘柄の一覧は、先に固定。**2026-11-19: 15 分足・SHORT（記録のみ）を追加**（プロンプト v2 `AGENT_PROMPT_JP_15M.md`、インジケーターは確定した足のパケットをラベルに出すよう変更、`tradingview-mcp` c05b8f5 をレビュー済み `tools/tradingview_mcp/REVIEW.md`）。**自動の記録**: `lens_auto.py check / run [--once]`（一覧は `universe` で固定済み: 10 銘柄、種 20261119。AI は Opus 5.5（2026-12-01 から。それまでは Fable 5.2）、セットアップの足だけ。Fable 5.2 が 5 件に 1 件を並走し `lens_shadow` に記録。Claude Code の CLI を、ツールなしで呼ぶ）。`tradingview-mcp` は `tools/tradingview_mcp/vendor/`（c05b8f5、`npm ci` 済み、Git の対象外）。**2026-11-19 済み**: TradingView Desktop（Microsoft Store 版 3.5.1.0。winget の版はハッシュ不一致で入れていない）。起動は `scripts/w5/launch_tv.ps1`（Store 版は WindowsApps から直接ではポートが開かず、`launch_tv_debug.bat` もパッケージ名の違いで見つけられないので、ローカルの写しから起動。VS Code から受け継ぐ `ELECTRON_RUN_AS_NODE` を外す。待ち受けは 127.0.0.1 のみ）。`check` 成功、`run --once` は 10 銘柄すべて「パケットなし」・エラー 0（インジケーターが未追加のため）。ログインなしでは銘柄が遅延版 `TSE_DLY:` になる → `lens_log.jq_code` で受け付けるよう直した。全テストは Git Bash から流す（PowerShell では `sh` がなく purge のテストが落ちる）。リアルタイムの契約はなし、遅延版で記録すると決定。`run` は確定の 20 分後に読む（`--delay-min`、既定 20）、1 周ごとに `lens_pass` を台帳に残す。**未了（利用者）**: TradingView にログイン（証券口座はつながない）→ 直した Pine を貼ってチャートに追加し、「Show packet preview on chart」をオン → `run --once` でパケットが取れるか確認。Claude Code に MCP を登録するなら、`tools/tradingview_mcp/claude_settings_proposal.json`（許す 17・拒む 67）を、自分で適用する |
| TradingAgents（無作為抽出） | `agents_sample.py draw` → `tools/tradingagents_bridge/run_agents.py`（TradingAgents の仮想環境）→ `agents_log.py add/score/summary`。強気 30 件まで。**検出できる差は、件数が少ないと大きい** |
| 指定銘柄 | `watchlist.py add --code ... --dossier <深掘りレポート>`。採点は 21・63・126 営業日（始値起点、母集団の平均との差。ベータ調整なし）。`watchlist.py annotate --seq N --status excluded/premise_failed --note 理由` で、既存の行に注記（追記専用。`summary` は、注記のある行を、本体と分けて出す）。現状: seq 0〜5 は excluded、seq 6〜10（5 銘柄、基準日 2026-11-13）は premise_failed |
| 市場全体の大幅下落の後の戻り | `drop_watch.py check/record/score/summary`。TOPIX −3% 以下の下落日（局面は 21 営業日で区切る）の後、基準 2（連れ安）・3（下落前に下げていない）・5（市場の戻りが半値未満）を全て満たす銘柄だけ記録。採点は、ベータ調整後の超過 − 同じ局面・区分の平均。12 局面まで結論を出さない。**次の下落（−3% 以下）で、戻りが半値に届く前に記録する**。仕様は `w5_protocol.md`「6 つの基準の固定」 |

## 5. 未完了（次にやること。優先順）
1. **深掘りレポート**（`scripts/w5/deep_dive.py`、`selectlib/deepdive.py`、仕様は `w5_protocol.md`「深掘りレポート」）: **実データで、10 銘柄を実行済み**（2026-11-16〜17。初回は約 4 分で、基準率の観測表を作り、以降は使い回す）。ETF・REIT・優先株は、対象外（エラーで止まる）。出力は `data/jquants/results/deep/`。**まとめて作る**: `deep_dive.py --codes 7203,6758,... --capital 3000000`（共通の準備を 1 回にする。準備 約 50 秒、最初の銘柄 約 30 秒、以降 1 銘柄 約 3 秒。1 銘柄ずつ作ったときと同じ結果になることを、テストと実データ（5 銘柄）で確認済み）。`eligible_daily` の中の重複した計算も、1 回にした（結果は同じ）。
2. **文脈を補う層**: EDINET（公式API v2。無料。キーは `~/.edinet_key`）の提出書類・大量保有報告書・自己株式の買付、yfinance の確認、を深掘りレポートに足す。規則: 出どころを記録、食い違ったら J-Quants が正、取得内容は、時点のまま保存（ハッシュ）。EDINET DB（edinetdb.jp、β版、第三者）は、規約を確認してから。
3. **大量保有報告書の検証**（事前固定から。新しい仮説。EDINET の提出日時で、時点を守れる）。
4. **ペーパートレード**（3 人格 + 比較 2: TOPIX 買い持ち、無作為。各 300 万円、現物・買いのみ）。人格案: 機械（SEL-C1）／配当（S2）／AI 裁量（TradingAgents が強気 + 関門 + 建玉の計算）。**腕の評価ではなく、運用の成立の確認**（腕は、件数の多い前向きの記録で見る）。`diagnose.py --capital 3000000` で、制約の大きさを測った（2026-11-17。上位 15・全額入れ替え・片道 15 bps。1,000 万円との比較。SEL-C1: 買えない銘柄の割合 51%（1,000 万円では 6%）、買った後の現金の割合 63%（21%）、年率 +2.3%（+8.1%）。**300 万円・15 銘柄では、1 単元が買えない銘柄が半分で、現金が 6 割余る。機械の人格は、銘柄数を減らす（例: 上位 5）など、設計の見直しが要る**）。（人格の構成・規則は、`w5_protocol.md`「ペーパートレード」で固定済み。開始は 2026-12-01 の始値、最初の判断は 11-30 の引け後。）**AI 裁量の抽選とレポート**: `paper_draw.py --holdings <保有銘柄>`（本番。抽選の行を、レポートの前に `ledger/paper.jsonl` へ）、`paper_draw.py --trial`（試運転。台帳に書かない）。母集団は、段階 A で、資金 300 万円の建玉の計算で 100 株以上の銘柄（2026-11-13 の時点で 352 銘柄。段階 A 全体は 914）。試運転（25 銘柄）: 合計 約 2.5 分（前は 約 51 分）、全銘柄が 100 株以上、関門に掛かったのは 1 銘柄。**判断の記録と模擬（2026-11-17 実装）**: 毎営業日の手順は (1) `paper_draw.py --holdings ...` → (2) `paper_ai.py prompt`（指示文を作る）→ Opus 5.5 に渡す → 出力をファイルに保存 → (3) `paper_ai.py record --output <ファイル> --model claude-opus-5-5 --opus-seconds .. --input-tokens .. --output-tokens .. --yen .. --unit-price ".."`（形の検証、判断の行と、時間・費用の行を台帳へ）→ (4) `paper_sim.py summary`（5 つの口座を、台帳と価格から計算し直す）。細目は `w5_protocol.md`「実装の細目」。試運転（25 銘柄、サブエージェント経由）: 25 行すべて形が正しく、買い 3 件（約 59 万円）、約 47 秒・約 10 万トークン（入出力の合計）。台帳は `results/paper_trial/paper_trial.jsonl`（本番と別）。**運用の注意**: 機械は、判断日（11-30、その後 21 営業日ごと）の前 5 営業日以内に、`forward.py record` の記録が要る（ないと、その窓は現金）。11-30 の引け後に、データを更新して記録する。配当の最初の買いは、記録上 2026-12-02（1 月の権利月）。**残り**: Opus 5.5 を毎日呼ぶ仕組み（API。キーを環境変数に。利用者）と、本当の費用の測定、費用の上限（利用者）、機械の過去の模擬（順位予測の過去の記録がないので、`diagnose.py` 側で）。前回の試運転の抽選は `results/paper_trial/draw_v1_2026-11-17.json`。
5. TradingAgents の最初の試運転（3 銘柄）: 6996.T は、`Underweight` で完了。2・3 番目は、途中で止めた。次回は、新しい日付で `agents_sample.py draw` から。モデル名は、TradingAgents の一覧にあるもの（`claude-haiku-4-5`・`claude-sonnet-5`）。使用量と費用を測る（`agents_log.py summary` の `cost_measure`）。
6. 利用者のタスク: `update_and_record.ps1 -AskKey` の最後までの結果の確認（`forward.py score` 以降）、`margin_interest` の期間の確認、EDINET のキーの取得。
7. 未了の技術的な課題: 予測モデル側の FIX-09 の (2)(3)（標本内残差の過小評価、リッジ罰則のパネル検証）。
8. 小さな未了: `watchlist.py score` をベータ調整後に直すか（`drop_watch.py` の採点は、調整済み）／`watchlist.py add` が ETF を受け付ける（深掘りレポートは、対象外）／大幅下落の定義の「下落前 21 日」などの閾値は、固定済み（結果に合わせて変えない）。
9. **Lens の 15 分足の自動記録は、保留（2026-12-02）**: TradingView の無料アカウントでは、日本株は遅延版（`TSE_DLY`）で、15 分足に切り替えられない（利用者が確認。サブスクが要る）。台帳 `lens.jsonl` は、`lens_universe` 3 行のまま、パケット 0 件（`run` は始めていない）。サブスクを決めたら、(1) `launch_tv.ps1` で起動 (2) Pine を載せ、「Show packet preview on chart」をオン、15 分足 (3) `lens_auto.py run --once` → `run`。それまで、プロンプト v4・Opus 5.5 本番・Fable 5 件に 1 件の並走・`agree_trade` は、そのまま固定。TradingView MCP の例外（`REVIEW.md` の 3b）は、載せ終えたら外す（`.claude/settings.json` から Pine の 5 つの許可を戻す）。
10. **ペーパーの最初の抽選と判断（2026-12-02 実施）**: データの更新が 12-02 になったため、判断日 = 2026-12-01、実行は 12-03 の始値（`w5_protocol.md`「ペーパーの開始日のずれ」）。抽選 20 銘柄（種 20261201）、AI 裁量（Opus 5.5、サブエージェント経由）は 20 行すべて有効、買い 5 件（4 件は 2027-02-01 実行の S2 候補、1 件 67370 は実行日 12-02 で、規則により遅れ扱い＝数えない）、見送り 15 件。時間・費用: レポート 70.8 秒、Opus 73.7 秒、合計 100,515 トークン（円換算は未記録）。**運用の注意**: サブエージェントは `data/` を読めない（`Read(./data/**)` の拒否）。指示文（`paper_ai.py prompt` の出力）と、その中の 20 個のレポートを、利用者が一時フォルダへコピーして渡した（元の指示文のハッシュ 20447cef…、パス置換後 b7c8a5ce…。規則・出力の形は変えていない）。毎日これを繰り返すのは重い → `paper_ai.py` に、置き場所を `data/` の外に出す（または API の）経路を足す案を検討。指示文に「実行できる最初の日」を書く仕組みも要る（今回、12-02 を選ばれた）。

## 6. 注意（過去に見つかった欠陥と、その扱い）
- **関門が「回避条件なし」でも、`red_flag` が真になっていた**（`startswith("回避")` が、「回避条件なし」にも一致）→ `is_avoid` で修正（2026-11-17）。台帳の watchlist seq 6〜10 に、誤った `red_flag=True` が残る（追記専用）。これらは premise_failed で、層別の集計から外れている。
- **watchlist の仮記録・テストの行**（seq 0〜5）は、見立ての当たり率に使わない（excluded）。
- 「買える日」の判定が、寄り付き後にストップ高になった銘柄まで除いていた（負の側に偏る）→ `JQ_EXEC=open` で修正版。規則・探索マップへの影響は、小さい。パターン図鑑の「再現 2」は、撤回。
- 上場銘柄表が、価格の最終日より前に終わるとき、最新日の母集団が空になる → `run_selection.extend_master` で修正。
- 台帳の時刻がハッシュに含まれていなかった → 新しい行から修正（古い行は、そのまま検証できる）。
- クラウドで作っていた HTML の報告書（Artifact）の生成器は、`tools/report_html/build.py`（実行すると `final_report.html` を出す）。内容は、2026-11-15 の時点。
