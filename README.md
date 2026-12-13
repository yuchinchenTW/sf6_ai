# SF6 現代舞離線訓練

### 從 GitHub 取得訓練紀錄

訓練器從專案根目錄的 `mai_training.sqlite3` 載入既有對戰經驗。安裝 Git LFS 後，執行下列指令下載程式與資料庫。已有本機訓練紀錄時，可將儲存庫下載到另一個資料夾。

```powershell
git lfs install
git clone https://github.com/yuchinchenTW/sf6_ai.git
cd sf6_ai
git lfs pull
```

### 換對手後沿用的對策

舞的按鍵、取消路線、招架和 DI 判斷在 P1、P2 共用。離線檔案 `sf6_normals.json` 收錄 31 位角色共 300 招能從指令唯一對上動作 ID、並有明確起手、單段有效時間、格擋幀差、段位及距離的通常技。連打派生、蓄力、多段、架式及有歧義的招式仍需專用對策或該對手的觀測樣本。檔案保留數值、篩選招式並連結動作編號，採 CC BY-SA 4.0 授權。[SuperCombo Wiki 原始幀表](https://wiki.supercombo.gg/w/Street_Fighter_6) · [SF6 Sensei 結構化幀表與授權](https://github.com/RyoSogawa/sf6-sensei/blob/main/NOTICE) · [SF6 Training Tools 動作對照](https://github.com/Wael3rd/SF6_Tools/tree/main/reframework/data/TrainingComboTrials_data/command_display) · [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/)

| 機制 | 對戰中的判斷 | 訓練器如何使用或驗證 |
| --- | --- | --- |
| Raw Rush、Parry Rush、DRC | 生綠衝從招架進場，最快輸入通常花一格。從可取消的通常技接綠衝取消花三格 | 分別辨識舞的裸綠衝和取消綠衝。地面命中確認後可選 DRC，報表區分送出按鍵、實際進入綠衝和打出的連段傷害。[Drive System](https://www.hotspawn.com/street-fighter/guide/street-fighter-6-drive-system) |
| Rush Normal、Rush Low、Rush Overhead、Rush Throw、Rush Pressure | 綠衝後的適用通常技命中或被擋時有額外四幀優勢。低段打站防，中段打蹲防，投需要進投距並等投無敵結束 | 舞可接後重、蹲中腳、前中或投。對手蹲下或有掩護時才把中段加入選項，確認命中才嘗試連結輔助中。依對手、局面及過去得失血比較起手；近幾次已用的起手會降權。[現代舞連段](https://www.sukoreru.com/sf6-modern-mai) |
| Rush Check、DR Confirm、DR Freeze | 對方衝近時才有截擊窗口，已在格擋硬直時須等到能動。綠衝停頓會影響輸入緩衝 | 依衝刺動作、相對速度、射程和接觸時間選截擊。初段截擊按鍵在相同衝刺幀被重複觀測時可保持到動作推進。命中以動作、連擊數和扣血確認。尚無獨立的引擎 Freeze 成功標籤。[綠衝停頓調整](https://dood.gg/en/street-fighter-6/patch-notes/) |
| Parry、Perfect Parry、Parry Punish | 打擊精準招架窗口為兩幀。取得打擊停頓需要正確方向，低段用下後，其餘地面打擊用後。飛行道具的精準招架不會凍結遠處對手 | 在牆邊或鬥氣偏低時，對已知通常技依實際段位及招架起手延遲送招架。第七版模組讀取 Training Reactions 使用的打擊招架訊號，確認對手還在同一招且舞打得到時選反擊。統計分開列出嘗試和觀測訊號。[精準招架說明](https://glossary.infil.net/?t=Perfect+Parry) · [遊戲訊號依據](https://github.com/Wael3rd/SF6_Tools/blob/main/reframework/autorun/TrainingReactions_v1.0.lua) |
| Raw DI、Counter DI、DI Reaction、DI Check、DI Cancel | DI 有兩次打擊裝甲。看見 DI 時，角色能行動或手上的招式仍能取消，才有反 DI 窗口 | 舞可從已知可取消的通常技接反 DI。對手力竭背牆、已出招抓空或 DI 揮空且硬直足夠時，可主動 DI。自己正在連段時也會重新檢查反 DI 窗口。[DI 規則](https://glossary.infil.net/?t=Drive+Impact) |
| Armor、Armor Break | 第三次及時命中的打擊能穿過 DI 的兩次裝甲，投及具破甲性質的招式也能處理 DI | 有一格 SA、距離夠近且能趕上時，可用舞的 SA1 破甲。三次普通技打穿裝甲和 HUD 的 Armor Break 字樣目前未獨立辨識。[舞 SA1 幀表](https://shoryu.site/character/mai) |
| Wall Splat、Crumple、Lock、Stun | 背牆擋 DI 可能貼牆；對手力竭時可能撞暈。DI 吃招後命中或打到收招可造成崩地。DI 接在仍未結束的連續格擋裡會顯示 Lock，無法靠這一下造成貼牆或撞暈 | 分開記錄崩地、貼牆與力竭撞暈。以對手的受擊動作、距離和無敵狀態決定追擊。主動 DI 會避開格擋硬直，Lock 字樣目前未獨立辨識。[Lock 與 Stun](https://sf6combo.kagewebsite.com/page/control-type-battle-hud/) · [遊戲共通動作資料](https://github.com/PsychoDrive-Dictator/psychodrive/tree/master/data/chars/common) |

普通投用 H 拆投。對 A.K.I. 的蛇行，舞會等到辨識出指令投 Entrapment 的起手才按 W 原地跳，避開後依剩餘硬直和距離決定是否追打。統計區分已輸入、確認拆投，以及在指令投有效期間跳起並確認對手抓空。舞在普通投射程內可抓正在招架的 A.K.I.，也可在自己的通常技被擋後，等對手格擋硬直和投技無敵結束再抓。靠牆時優先後摔換邊。[A.K.I. 招式表](https://shoryu.site/character/aki) · [舞的普通投](https://shoryu.site/character/mai)

在 Fighting Ground 的離線訓練場、本機雙人或 CPU 對戰使用現代操作不知火舞。預設透過 REFramework 讀取雙方角色、動作 ID、位置、體力、鬥氣與 SA 槽。舞會比較同一角色、同一動作與距離下，不同回應打出的 HP 和自己吃的傷害。

在離線訓練場或播放重播時，可按 **F9** 開始錄製，再按 **F9** 結束。REFramework 面板會顯示錄製狀態、樣本數及檔名。每次錄製會在遊戲的 `reframework/data/` 下建立 `mai_match_日期_時間_影格.jsonl`，每行包含發佈影格、模式及雙方的動作、指令、血量、位置、鬥氣、SA 等原始觀測。模式 2 代表離線訓練，24 代表重播。F8 啟動現有的離線 AI。SF6 版 REFramework 會在自訂房實戰期間停用 Lua，自訂房錄製可使用賽後可播放的重播。[REFramework 對戰模式判定](https://github.com/praydog/REFramework/blob/master/shared/sdk/SF6Utility.cpp)

**P1 是 CPU、P2 是舞**時，在本機對戰選邊畫面把鍵盤分配到 P2，P2 選現代舞，P1 設為 CPU。雙擊 `start_mai_p2.cmd`，進入對戰後按 **F8**。啟動另一席位前先以 **F10** 結束已開啟的訓練器。兩個席位沿用相同鍵位與學習紀錄。更新遊戲端腳本後，已開著的 SF6 需要在 REFramework 的 ScriptRunner 按一次 **Reset Scripts** 或重開遊戲。

1. 在 SF6 選 P1 現代舞，使用下表的鍵位。想練拆投時，可錄製假人的近身投和打擊並隨機播放。
   P2 可以自由換角色，程式會按對手角色編號保存、選用逐招對策。要單看對 A.K.I. 的傷害與無傷紀錄，執行 `python mai_trainer.py stats --fighter 13`。
2. 雙擊 `start_mai.cmd`。切回遊戲，在任意距離按 **F8** 開始。近身普通投與通常的連段起手限制在 0.72 以內。擋下對手招式、觀察到對手還有時間收招時，舞也會在 0.72 至 0.90 的距離試中攻擊。命中後只要遊戲的連擊計數持續，就會繼續輸入輔助連段。對手格擋起手時，舞會停止追打。
3. **F8** 暫停或繼續，**F10** 結束。失去遊戲焦點或模組資料中斷時也會暫停。下次雙擊同一檔案即可接著練。

近身可嘗試抓投、延遲拆投、輔助連段、站防、蹲防、後跳、後撤或招架。偵測到格擋時，單獨學習擋下該招後的反擊。對手留在地面且距離夠遠，或被擊倒後還有時間時，舞可用普通扇、蓄力扇或 OD 扇起手。有至少四格鬥氣時，也可以長按 L＋I 丟 OD 雙扇。舞收招後可跟著扇子走，觀察到格擋後按距離選綠衝、近身輕攻擊或投；扇子命中且來得及時可用中攻擊接連段。報表會列出各種扇子的嘗試次數，以及出扇後的選擇和雙方傷害。

舞主動綠衝可接後重攻擊、蹲中攻擊或近身投。蹲中攻擊可以比後重更早出手，確認命中後接必殺技；進場投會等到進入投距且對手的投無敵和硬直結束。同一對手最近三次用過的起手會降低選擇權重。對手裸綠衝時，舞依靠近速度與距離重新判斷截擊；對手取消綠衝時，也會檢查自己是否還在硬直。報表列出雙方各種綠衝起手、結果與傷害。

主動綠衝和角落鬥氣反轉會預留 1.5 格鬥氣。地面確認命中後，場中央的綠衝取消預留一格，OD 龍炎舞預留半格。舞背靠牆時兩者都預留兩格。首次綠衝取消可以用到力竭的條件，是同一對手、同一起手動作、相同連擊數和起手傷害已有至少兩筆綠衝目標連段紀錄，而且最近最多六筆實際追加傷害的最低值足以收掉剩餘血量。[綠衝取消與力竭](https://note.com/mochimochi_sf/n/n08a56f1b4f06?hl=en)

舞力竭背牆時，若對手出 DI、舞有兩格 SA，且剩餘格擋硬直和輸入延遲容許在撞牆前出招，會緩衝地面 SA2。報表分別列出 SA2 嘗試次數與觀測到的命中。桑吉爾夫的蓄力重拳進入釋放動作後，舞會依格擋紀錄的接觸幀嘗試招架。[舞的 SA2 幀表](https://shoryu.site/character/mai)

對手從地面走進 0.72 到 1.35 的範圍，舞可用蹲中攻擊（S＋J）截擊。近處出現跳躍輸入時先站防，確認已離地且在對空距離內時出招。地面搶招會扣除觀測到的輸入延遲，起手命中後可接必殺技，滿三格時優先嘗試 SA3。自己的通常技被擋、對手仍在近處時，舞也會嘗試走近摔，重新確認距離、對方硬直和投技無敵後才按 H。統計會列出摔中、被拆、被打斷和其他未確認結果。

### 傷害與無傷紀錄

綠衝後重打中時，舞依命中當幀的距離選下一擊。對手進入受擊動作 268 且距離至少 0.85 時，接第二次重攻擊完成目標連段。貼近命中時可接輔助中，再依資源選 OD 龍炎舞、第二次綠衝或重龍炎舞接輕必殺忍蜂。滿三格 SA 可以接 SA3／CA。若同一情境的傷害樣本還少，舞有兩格以上 SA 且能接 OD 超必殺時，優先嘗試這條路線。起手被擋就停止。[舞的現代操作連段](https://note.com/nimparo/n/n9333c464b135?hl=en)

OD 龍炎舞確認命中且有足夠的輸入幀時，舞會提前輸入手動 SA2（236236＋中）或 SA3／CA（214214＋重），以取得手動輸入的傷害。若取樣跳過準備時間，則在取消窗口使用現代快捷鍵。[SF6 Training Tools 動作對照](https://github.com/Wael3rd/SF6_Tools/tree/main/reframework/data/TrainingComboTrials_data/command_display)

對 A.K.I. 的 SA1、SA3／CA，舞先防守，確認攻擊判定結束後按距離與收招時間反擊。SA2 有分段攻擊，舞擋到後段且來得及打到對手時才嘗試懲罰。[A.K.I. 招式幀表](https://shoryu.site/character/aki)

舞內戰依啟動時選擇的 P1／P2 席位區分敵我。對手普通投起手時，會檢查距離及我方剩餘起身幀數來輸入拆投。對手蹲中腳、掃腿進入攻擊窗口時選蹲防，前中攻擊則選站防。主動綠衝可以跟扇子或趁對手倒地進場。蹲中腳打上 DI 裝甲時，即使讀到扣血與連擊數，也會保留反 DI 的取消機會。

對手舞有 2.9 格以上 SA 時，會把可能在起手中蓄滿三格也算進風險。雙方在地面立回且沒有扇子掩護時，舞會避開曾被蹲中拳確反的中距離蹲中腳，以及剛超出蹲中腳射程時的重攻擊搶招。對手走進蹲中腳尖端仍可截擊，看到可罰的收招也可直接反擊。近身擋住跳中腳或跳重腳後，舞會在對手落地時轉為蹲防，防備落地蹲輕腳。

對 A.K.I. 的通常技、蛇連咬與多段 Cruel Fate，舞會比對最後攻擊幀、自己的硬直、距離，以及是否剛擋住同一招。近身只剩四至五幀時，可以用蹲輕拳（S＋U）起手。背靠角落時，有空間就往中央走，貼身出現可投機會時優先後摔換邊。擋住近身綠衝壓制且至少三格鬥氣時，可用鬥氣反擊推開對手。[A.K.I. 幀表](https://robkof.com/sf6-frame-data/?character=aki) · [舞的通常技幀表](https://shoryu.site/character/mai)

綠衝對策按對手角色區分生綠衝與通常技取消綠衝，記錄後續最多三招的順序。同一串攻擊在相同距離至少量到三次接觸後，舞才用最早接觸幀估計能否插招。近距離生綠衝可以直接截擊。舞會蹲防 A.K.I. 的綠衝蹲輕腳、蹲中腳，辨識到中段則站防。統計中的 `rush_raw/634/623` 代表 A.K.I. 生綠衝 → 蹲中腳 → 蹲中拳。[各角色動作表](https://github.com/Wael3rd/SF6_Tools/tree/main/reframework/data/TrainingComboTrials_data/command_display)

反 DI 命中造成崩地後，舞會檢查自身收招、對手硬直和距離，選擇來得及接上的追打。統計單獨列出接上次數與追加 HP。蹲中腳截擊命中後，若舞已力竭或剩不到兩格鬥氣，有兩格 SA 時可在射程內直接接 SA2。

舞會記錄哪些距離和前進動作容易讓蹲中攻擊被打斷。相似情況反覆吃傷時，會短暫蹲防再觀察。對手發動鬥氣衝擊（DI）時，舞會檢查距離、硬直和剩餘鬥氣，優先用 DI 回擊；低鬥氣時可改用招架。對手空摔或攻擊進入收招時，舞會依距離和雙方剩餘硬直選擇反擊。統計的「收招反擊連段」記錄嘗試次數與確認起手命中的次數，判定依據是動作和扣血。

`mai_training.sqlite3` 保存每次回應前後的狀態、意圖執行的招式、遊戲回報的動作編號、格擋事件、資源變化、打出 HP 與承受 HP。傷害採累積扣血量，雙方同時掉血時會分開記。飛行道具延遲命中或持續連段的傷害，可能出現在下一次回應的觀察區間。

比較選項時，承受相同比例的傷害扣分為打出傷害得分的三倍，任何吃傷另扣分。模型也考慮花掉的資源、格擋與完整無傷勝場。連續監看到上一回合 KO、新回合雙方滿血、之後對手 KO，才會評估該本機回合是否無傷獲勝。中途加入、暫停或訓練假人重置的紀錄可供逐招學習。

執行 `python mai_trainer.py stats` 可看累積打出／吃傷 HP、完整回合與無傷勝場，並比較常見對手招式下各回應的樣本數和平均傷害。加上 `--fighter 1 --move 600` 可用實際角色和動作 ID 篩選。新模式會參考舊版 `mai_policy.json` 的出招偏好；後續逐招紀錄直接存入 SQLite。

現代舞在訓練場確認地面起手命中後，會優先練當下可用、嘗試次數最少的連段。在本機對戰，程式會按起手、距離、牆邊位置、焰庫存、鬥氣及 SA 比較實測追加傷害。掉連記為零追加；KO 截短或偵測到回血的樣本只計練習次數。不同對手共用這些連段經驗。執行 `stats` 可看各路線的嘗試次數、追加成功次數和平均追加 HP。

可練路線包括蹲中腳綠衝接後重、牆邊綠衝接星孔雀、輔助中接蹲輕再取消輕忍蜂，以及依資源選用的龍炎舞與 SA 收尾。兩份參考攻略列出了各路線對命中狀態和位置的要求。[現代舞連段筆記](https://note.com/emesirna/n/n2c8e7704f15b) · [舞的連段與版本差異](https://sf6-genten.com/character/mai/category/combo)

要測木樁輸出，進離線訓練場、讓對手站立，執行 `start_mai.cmd --combo-drill 90` 再切回遊戲，可用 F8 或 F10 提早結束。舞會接近木樁，輪流以輔助重、輔助中和蹲中起手。要單測 CA，將舞的體力調到四分之一以下，SA 設三格；測普通 SA3 時將舞的體力調回四分之一以上。測完的交手會進入同一份 SQLite。`stats` 會按遊戲實際命中的 SA1、SA2、SA3、CA 或全程未使用 SA 列出最高單套與交手編號。

高傷害練習涵蓋單次或兩次綠衝取消、近身重攻擊確反接蓄力 OD 扇、OD 忍蜂浮空接跳中等起手，再依站位與資源練不同收尾。攻略的數字用來比較實測差距，資料庫只登錄遊戲打出來的傷害。[現代舞分起手連段表](https://note.com/dos236236/n/n6836b670b117) · [普通 SA3 和 CA 同路線比較](https://tomoyuki65.com/modern-mai-combos-for-beginners-in-sf6)

| 動作 | 現代鍵位 |
| --- | --- |
| 跳、左、蹲、右 | W、A、S、D |
| 輕、中、重攻擊 | U、J、K |
| 必殺技、輔助連段 | I、L |
| 鬥氣衝擊、鬥氣招架 | Y、O |
| 普通投、拆投 | H |

輕輔助連段按住 L 並連按 U，中輔助連段按住 L 並連按 J。進入遊戲的輸入履歷可確認抓投、拆投與連段的按鍵。

對手近身出現較長收招時，舞可選重輔助連段（L 加 K）。舞受擊或仍在格擋硬直時會優先防守。低火焰庫存且至少有一格 SA 時，舞可從命中的中攻擊嘗試接 SA1 補火。火焰數會參考角色狀態欄位、SA1 收招與強化必殺技來估算。遠距離的扇子命中或被擋後，舞會考慮跟著扇子走近，鬥氣充足時也可接綠衝。

舞背靠左牆或右牆時會依對手位置決定方向。貼身遇到地面待機對手時可用後摔換邊，成功擋下近身攻勢且鬥氣足夠時可用前方向加 Y 嘗試鬥氣反擊。SA 滿三格時，舞優先在確認命中或近身反擊機會輸入 S＋K＋I。統計會分開列出輸入 SA3 的次數，以及遊戲動作和扣氣都確認發動的次數。

統計中的「確認命中」需要同時看到起手動作、連擊數與扣血。每條路線會顯示嘗試次數、確認次數、最高段數及最高連段傷害。整段對戰的打出與承受傷害則記在回合紀錄。

遊戲端腳本為 `reframework/autorun/mai_telemetry.lua`，狀態輸出到遊戲目錄下的 `reframework/data/mai_telemetry.json`。在其他遊戲安裝位置執行時可指定 `--game-dir`。套件來源為 [REFramework](https://github.com/praydog/REFramework-nightly/releases)，欄位參考了 [SF6 Training Tools](https://github.com/Wael3rd/SF6_Tools)。

舊版畫面模式可用 `python mai_trainer.py --screen` 啟動，提供原有距離與傷害差學習。執行 `python mai_trainer.py setup` 可重新校正畫面；加入 `--custom-keys` 可自訂舊版的七個按鍵。進階動作使用上表的現代鍵位。校正資料存在 `mai_setup.json`。

執行環境為 Windows、Python 3.10 以上、Tk、NumPy、OpenCV、Pillow 和 mss。
