# レビューの記録: tradingview-mcp（取り込み前の確認。2026-11-19）

対象: https://github.com/tradesdontlie/tradingview-mcp 、コミット **c05b8f5755ed8e64ea242de88ddbf46aa24d56a4**（2026-07-28）。この固定のコミットだけを使う。上流が更新されたら、差分を読んでから進める。
読んだ範囲: `package.json`・`package-lock.json`、`src/connection.js`・`src/core/*.js`（外部への通信・プログラムの実行・更新・UI 操作・配信・ラベルの読み取り）、`src/tools/*.js`（84 のツールの一覧）、起動スクリプト、SECURITY.md。全行は読んでいない（下の検索で、危ない所を絞って読んだ）。

## 何をするものか
TradingView Desktop（Electron）を、`--remote-debugging-port=9222`（Chrome DevTools Protocol）で起動し、ローカルの Node から、画面の中の JavaScript を実行して、チャートの状態・インジケーターの値・ラベル・表を読む／操作する。MCP サーバー（Claude Code から使う）と、CLI（`tv`）の両方。

## 分かったこと
- **依存**: `@modelcontextprotocol/sdk`、`chrome-remote-interface` の 2 つ（lock の中で 173 パッケージ）。インストール時に動くスクリプト（hasInstallScript）は、ない。
- **接続先**: CDP は `127.0.0.1:9222`（環境変数で変えられる）。起動スクリプトは `--remote-debugging-port` だけを付ける（待ち受けは、既定でローカルのみ）。
- **外部への通信**: TradingView のサーバーだけ。ログイン中のセッション（cookie）を使う: アラートの作成・一覧・削除（pricealerts.tradingview.com）、ウォッチリストの変更、保存済みの Pine の読み出し、Pine のコンパイル（pine-facade）、銘柄の検索。第三者のサーバー・送信（テレメトリ）は、見つからなかった。
- **プログラムの実行**: `tv_launch` は TradingView を強制終了（taskkill）して、デバッグモードで再起動する。`tv_update` は `git pull` と `npm ci` で、自分を更新する（**固定のコミットが崩れる**）。
- **任意の操作**: `ui_evaluate`（ログイン中の画面で、任意の JavaScript を実行）、`ui_click`・`ui_mouse_click`・`ui_keyboard`・`ui_type_text`・`ui_open_panel`（取引パネル `trading` も開ける）。**TradingView に証券口座をつないでいると、注文の操作まで届きうる。**
- **書き換える操作**: アラート・ウォッチリスト・描画・Pine の保存・レイアウト・タブ・リプレイの売買（`replay_trade`）。
- **配信**（`tv stream ...`）: 0.3〜2 秒ごとに画面を読み、前回と違えば、JSON の 1 行を標準出力に出す（重複は出さない）。
- **ラベルの読み取り**（`data labels` / `data_get_pine_labels`）: ラベルの文字列を、切らずに返す。

## インジケーター側の問題（このプロジェクトの写しで直した）
`ai-agent-lens.pine` の表（パネル）と確認用のラベルは、`barstate.islast` で描かれ、**作りかけの足（確定前）の値を、値動きのたびに出し直す**。アラート（`alert.freq_once_per_bar_close`）だけが、確定した足ごとに 1 回。→ 手元の写しで、ラベルに「最後に確定した足」のパケットを出すように変更（`confirmedPacket`。2026-11-19）。自動の記録は、表ではなく、**このラベル**を読む。TradingView には、変更後の写しを、貼り直す。

## 使い方の条件（守ること）
1. **TradingView に、証券口座（取引パネルの接続）をつながない。** つないでいる場合は、使わない。
2. デバッグモードは、使うときだけ。終わったら、普通の起動に戻す。ポート 9222 を、外に開かない（ファイアウォールの例外を作らない）。
3. Claude Code の権限で、**読む操作と、銘柄・時間軸の切り替えだけ**を許す。それ以外（`ui_*`・`tv_update`・`tv_launch`・`alert_*`・`watchlist_add*`・`watchlist_remove`・`draw_*`・`pine_*`（`pine_get_source` 以外）・`replay_*`・`layout_*`・`tab_*`・`batch_run`・`indicator_set_inputs`）は、拒む。
3b. **条件 3 の例外（2026-12-02、利用者の決定。Lens の Pine を載せるためだけ）**: 次の 5 つだけを、拒むリストから外してよい: `pine_set_source`・`pine_save`・`pine_compile`・`pine_smart_compile`・`pine_get_errors`。貼る内容は `tools/tradingview_ai_lens/ai-agent-lens.pine` だけ（貼る前に、ハッシュを台帳の備考に記録し、ファイルと一致を確かめる）。`chart_manage_indicator`・`indicator_*`・`ui_*`・`alert_*`・`draw_*`・`layout_*`・`pine_new`・`pine_open`・`pine_list_scripts` などは、拒むまま。チャートへの追加が、`pine_smart_compile` で足りない場合に限り、`chart_manage_indicator` を、そのときの利用者の決定で足す（未決）。設定の書き換えは、利用者が自分で行う（`claude_settings_pine_relax.json`）。載せ終えたら、この例外は、設定から外して、条件 3 に戻す。**（2026-12-02 に外した。Pine の 5 つの許可は、拒否に戻した。）**`lens_auto.tv()` は、これでも読み取りと銘柄・時間軸の切り替えしか通さない（変えない）。
4. `npm ci`（lock のとおり）で入れる。`npm install`（版が動く）は使わない。
5. 配信の出力は、外部のサービスに送らない（記録は、手元の台帳だけ）。
6. 利用規約: 非公式の道具。自動での読み取りが、TradingView の利用規約に触れないかは、利用者が確認する。

## 結論
悪意のある挙動は、見つからなかった。危険は、**道具の力が大きいこと**（ログイン中の画面での任意の JavaScript・クリック・自己更新）。上の条件（特に、証券口座をつながない・権限を読む操作に絞る）を守れば、Lens のパケットを読む用途には使える。
