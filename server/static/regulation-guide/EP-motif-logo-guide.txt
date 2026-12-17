EP DNA motif 序列圖

連線 /regulation → 載入 EP 既有 FIMO 對應的參考 motif → 提交分析。
或者上傳自己的 CSV/TSV，選 motif_logo。必要欄：motif_id,position,A,C,G,T。position從1連續；每次最多12個motif，每個最多100位置。
params: {"matrix_type":"probabilities","logo_scale":"information","reverse_complement":false}
counts: 整數計數；probabilities: 每列和為1；不可輸入log-odds PWM或只有p值的富集表。
可用 motif_ids 明選部分motif。reverse_complement 同時反轉位置並互換A/T與C/G。

輸出PNG、SVG、機率/高度/資訊量CSV、來源CSV及metrics。information採2-H、均勻背景，未做小樣本修正；probability採單純機率。
較大字母表示較高序列偏好，不表示TF活性、親和力或富集顯著性。富集檢定仍使用既有fisher/motif_sweep；不混入logo高度。

EP-motif-logo-reference.tsv是真實EP資料庫矩陣，依既有FIMO結果精確motif ID選取。不是樣本新估計的motif。來源hash見EP-motif-logo-provenance.json。
EP-motif-logo-counts-template.csv僅格式示例，不是研究數據。
