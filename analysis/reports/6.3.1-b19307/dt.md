# 设备树

由 `analysis/scripts/60_device_tree.sh` 生成。DTB 来自 `vendor_boot`、`boot` 和 `dtbo`。

## 每个 DTB 的根节点

| 文件 | model | compatible | qcom,msm-id | qcom,board-id | 行数 |
|---|---|---|---|---|---:|
| `dtbo_000.dts` | `"Qualcomm Technologies, Inc. Alor ATP + Peach WLAN + ST54L + Kundu"` | `"qcom,alor-atp", "qcom,alor", "qcom,alorp-atp", "qcom,alorp", "qcom,atp"` | `<0x2d7 0x10000 0x2ad 0x10000>` | `<0x10021 0x00>` | 14779 |
| `dtbo_001.dts` | `"Qualcomm Technologies, Inc. Alor CDP + WCN7750 WLAN + Kundu"` | `"qcom,alor-cdp", "qcom,alor", "qcom,cdp", "qcom,alorp-cdp", "qcom,alorp"` | `<0x2d7 0x10000 0x2ad 0x10000>` | `<0x10001 0x00>` | 15168 |
| `dtbo_002.dts` | `"Qualcomm Technologies, Inc. Alor CDP + Peach WLAN + Kundu"` | `"qcom,alor-cdp", "qcom,alor", "qcom,cdp", "qcom,alorp-cdp", "qcom,alorp"` | `<0x2d7 0x10000 0x2ad 0x10000>` | `<0x20001 0x00>` | 15252 |
| `dtbo_003.dts` | `"Qualcomm Technologies, Inc. Alor Interposer MTP"` | `"qcom,alor-mtp", "qcom,alor", "qcom,mtp"` | `<0x2c0 0x20000 0x2c0 0x10000>` | `<0x08 0x00>` | 18100 |
| `dtbo_004.dts` | `"Qualcomm Technologies, Inc. Alor Interposer MTP"` | `"qcom,alor-mtp", "qcom,alor", "qcom,mtp"` | `<0x10002c0 0x10000 0x10002c0 0x20000>` | `<0x08 0x00>` | 17810 |
| `dtbo_005.dts` | `"Qualcomm Technologies, Inc. Alor Interposer QRD + ST54L + Pandeiro"` | `"qcom,alor-qrd", "qcom,alor", "qcom,qrd"` | `<0x2c0 0x20000 0x2c0 0x10000>` | `<0x2000b 0x00>` | 17510 |
| `dtbo_006.dts` | `"Qualcomm Technologies, Inc. Alor Interposer QRD + ST54L + Pandeiro"` | `"qcom,alor-qrd", "qcom,alor", "qcom,qrd"` | `<0x10002c0 0x10000 0x10002c0 0x20000>` | `<0x2000b 0x00>` | 17392 |
| `dtbo_007.dts` | `"Qualcomm Technologies, Inc. Alor Interposer RCM"` | `"qcom,alor-rcm", "qcom,alor", "qcom,rcm"` | `<0x2c0 0x20000 0x2c0 0x10000>` | `<0x15 0x00>` | 17942 |
| `dtbo_008.dts` | `"Qualcomm Technologies, Inc. Alor Interposer RCM"` | `"qcom,alor-rcm", "qcom,alor", "qcom,rcm"` | `<0x10002c0 0x10000 0x10002c0 0x20000>` | `<0x15 0x00>` | 17824 |
| `dtbo_009.dts` | `"Qualcomm Technologies, Inc. Alor MTP + WCN7750 WLAN + PM7750BA SMB1500 + ST54L + Panderio"` | `"qcom,alor-mtp", "qcom,alor", "qcom,mtp", "qcom,alorp-mtp", "qcom,alorp"` | `<0x2d7 0x10000 0x2ad 0x10000>` | `<0x10008 0x00>` | 15646 |
| `dtbo_010.dts` | `"Qualcomm Technologies, Inc. Alor MTP + WCN7750 WLAN + PM7750BA SMB1398 + ST54L + Panderio"` | `"qcom,alor-mtp", "qcom,alor", "qcom,mtp", "qcom,alorp-mtp", "qcom,alorp"` | `<0x2d7 0x10000 0x2ad 0x10000>` | `<0x20008 0x00>` | 15627 |
| `dtbo_011.dts` | `"Qualcomm Technologies, Inc. Alor MTP + Peach WLAN + PMIH010X SMB1398 + SN220U + Panderio"` | `"qcom,alor-mtp", "qcom,alor", "qcom,mtp", "qcom,alorp-mtp", "qcom,alorp"` | `<0x2d7 0x10000 0x2ad 0x10000>` | `<0x30008 0x00>` | 15862 |
| `dtbo_012.dts` | `"Qualcomm Technologies, Inc. Alor QRD + WCN7750 WLAN + Kundu"` | `"qcom,alor-qrd", "qcom,alor", "qcom,alorp-qrd", "qcom,alorp", "qcom,qrd"` | `<0x2d7 0x10000 0x2ad 0x10000>` | `<0x1000b 0x00>` | 15152 |
| `dtbo_013.dts` | `"Qualcomm Technologies, Inc. Alor QRD + Peach WLAN + Kundu"` | `"qcom,alor-qrd", "qcom,alor", "qcom,alorp-qrd", "qcom,alorp", "qcom,qrd"` | `<0x2d7 0x10000 0x2ad 0x10000>` | `<0x2000b 0x00>` | 15236 |
| `dtbo_014.dts` | `"Qualcomm Technologies, Inc. Alor QRD +  WCN7750 WLAN + QUP1_SE5 + Kundu"` | `"qcom,alor-qrd", "qcom,alor", "qcom,alorp-qrd", "qcom,alorp", "qcom,qrd"` | `<0x2d7 0x10000 0x2ad 0x10000>` | `<0x1010b 0x00>` | 15096 |
| `dtbo_015.dts` | `"Qualcomm Technologies, Inc. Alor RCM + WCN7750 WLAN + Kundu"` | `"qcom,alor-rcm", "qcom,alor", "qcom,rcm", "qcom,alorp-rcm", "qcom,alorp"` | `<0x2d7 0x10000 0x2ad 0x10000>` | `<0x10015 0x00>` | 15161 |
| `dtbo_016.dts` | `"Qualcomm Technologies, Inc. Alor RCM + Peach WLAN + Kundu"` | `"qcom,alor-rcm", "qcom,alor", "qcom,rcm", "qcom,alorp-rcm", "qcom,alorp"` | `<0x2d7 0x10000 0x2ad 0x10000>` | `<0x20015 0x00>` | 15245 |
| `dtbo_017.dts` | `"Qualcomm technologies, Inc. ALOR RUMI"` | `"qcom,alor-rumi", "qcom,alor", "qcom,rumi"` | `<0x2ad 0x10000>` | `<0x0f 0x00>` | 10839 |
| `dtbo_018.dts` | `"Qualcomm Technologies, Inc. Alor XR MTP"` | `"qcom,alor-mtp", "qcom,alor", "qcom,mtp", "qcom,alorp-mtp", "qcom,alorp"` | `<0x2d7 0x10000 0x2ad 0x10000>` | `<0x40008 0x00>` | 15477 |
| `dtbo_019.dts` | `"Qualcomm Technologies, Inc. Canoe ATP + ST54L + Pandeiro"` | `"qcom,canoe-atp", "qcom,canoe", "qcom,canoep-atp", "qcom,canoep", "qcom,atp"` | `<0x2d3 0x30000 0x2d2 0x30000 0x2e7 0x20000 0x2e7 0x10000>` | `<0x21 0x00>` | 16429 |
| `dtbo_020.dts` | `"Qualcomm Technologies, Inc. Canoe ATP + ST54L + Pandeiro"` | `"qcom,canoe-atp", "qcom,canoe", "qcom,canoep-atp", "qcom,canoep", "qcom,atp"` | `<0x295 0x20000 0x294 0x10000 0x294 0x20000 0x1000294 0x10000 0x295 0x10000 0x1000295 0x10000 0x1000294 0x20000 0x1000295 0x20000>` | `<0x21 0x00>` | 16660 |
| `dtbo_021.dts` | `"Qualcomm Technologies, Inc. Canoe CDP + Kiwi WLAN + SN300U + Pandeiro + No L3K"` | `"qcom,canoe-cdp", "qcom,canoe", "qcom,canoep-cdp", "qcom,canoep", "qcom,cdp"` | `<0x2d3 0x30000 0x295 0x20000 0x294 0x10000 0x2e7 0x10000 0x294 0x20000 0x2d2 0x30000 0x1000294 0x10000 0x295 0x10000 0x2e7 0x20000 0x1000295 0x10000 0x1000294 0x20000 0x1000295 0x20000>` | `<0x30101 0x00>` | 34730 |
| `dtbo_022.dts` | `"Qualcomm Technologies, Inc. Canoe CDP + Kiwi WLAN + SN300U + Pandeiro"` | `"qcom,canoe-cdp", "qcom,canoe", "qcom,canoep-cdp", "qcom,canoep", "qcom,cdp"` | `<0x295 0x20000 0x294 0x10000 0x294 0x20000 0x1000294 0x10000 0x295 0x10000 0x1000295 0x10000 0x1000294 0x20000 0x1000295 0x20000>` | `<0x30001 0x00>` | 17670 |
| `dtbo_023.dts` | `"Qualcomm Technologies, Inc. Canoe CDP + Kiwi WLAN + SN300U + Pandeiro"` | `"qcom,canoe-cdp", "qcom,canoe", "qcom,canoep-cdp", "qcom,canoep", "qcom,cdp"` | `<0x2d3 0x30000 0x2d2 0x30000 0x2e7 0x20000 0x2e7 0x10000>` | `<0x30001 0x00>` | 16939 |
| `dtbo_024.dts` | `"Qualcomm Technologies, Inc. Canoe CDP + ST54L + Kundu"` | `"qcom,canoe-cdp", "qcom,canoe", "qcom,canoep-cdp", "qcom,canoep", "qcom,cdp"` | `<0x2d3 0x30000 0x2d2 0x30000 0x2e7 0x20000 0x2e7 0x10000>` | `<0x01 0x00>` | 16645 |
| `dtbo_025.dts` | `"Qualcomm Technologies, Inc. Canoe CDP + ST54L + Kundu"` | `"qcom,canoe-cdp", "qcom,canoe", "qcom,canoep-cdp", "qcom,canoep", "qcom,cdp"` | `<0x295 0x20000 0x294 0x10000 0x294 0x20000 0x1000294 0x10000 0x295 0x10000 0x1000295 0x10000 0x1000294 0x20000 0x1000295 0x20000>` | `<0x01 0x00>` | 17606 |
| `dtbo_026.dts` | `"Qualcomm Technologies, Inc. Canoe CDP + ST54L + Pandeiro + I2S"` | `"qcom,canoe-cdp", "qcom,canoe", "qcom,canoep-cdp", "qcom,canoep", "qcom,cdp"` | `<0x2d3 0x30000 0x2d2 0x30000 0x2e7 0x20000 0x2e7 0x10000>` | `<0x20101 0x00>` | 13113 |
| `dtbo_027.dts` | `"Qualcomm Technologies, Inc. Canoe CDP + ST54L + Pandeiro + I2S"` | `"qcom,canoe-cdp", "qcom,canoe", "qcom,canoep-cdp", "qcom,canoep", "qcom,cdp"` | `<0x295 0x20000 0x294 0x10000 0x294 0x20000 0x1000294 0x10000 0x295 0x10000 0x1000295 0x10000 0x1000294 0x20000 0x1000295 0x20000>` | `<0x20101 0x00>` | 16077 |
| `dtbo_028.dts` | `"Qualcomm Technologies, Inc. Canoe CDP + ST54L + Pandeiro + No L3K"` | `"qcom,canoe-cdp", "qcom,canoe", "qcom,canoep-cdp", "qcom,canoep", "qcom,cdp"` | `<0x2d3 0x30000 0x295 0x20000 0x294 0x10000 0x2e7 0x10000 0x294 0x20000 0x2d2 0x30000 0x1000294 0x10000 0x295 0x10000 0x2e7 0x20000 0x1000295 0x10000 0x1000294 0x20000 0x1000295 0x20000>` | `<0x20201 0x00>` | 34902 |
| `dtbo_029.dts` | `"Qualcomm Technologies, Inc. Canoe CDP + ST54L + Pandeiro"` | `"qcom,canoe-cdp", "qcom,canoe", "qcom,canoep-cdp", "qcom,canoep", "qcom,cdp"` | `<0x2d3 0x30000 0x2d2 0x30000 0x2e7 0x20000 0x2e7 0x10000>` | `<0x20001 0x00>` | 16995 |
| `dtbo_030.dts` | `"Qualcomm Technologies, Inc. Canoe CDP + ST54L + Pandeiro"` | `"qcom,canoe-cdp", "qcom,canoe", "qcom,canoep-cdp", "qcom,canoep", "qcom,cdp"` | `<0x295 0x20000 0x294 0x10000 0x294 0x20000 0x1000294 0x10000 0x295 0x10000 0x1000295 0x10000 0x1000294 0x20000 0x1000295 0x20000>` | `<0x20001 0x00>` | 17956 |
| `dtbo_031.dts` | `"Qualcomm Technologies, Inc. Canoe QRD + ST54L + Kundu"` | `"qcom,canoe-qrd", "qcom,canoe", "qcom,canoep-cdp", "qcom,canoep", "qcom,qrd"` | `<0x2d3 0x30000 0x2d2 0x30000 0x2e7 0x20000 0x2e7 0x10000>` | `<0x0b 0x00>` | 16402 |
| `dtbo_032.dts` | `"Qualcomm Technologies, Inc. Canoe QRD + ST54L + Kundu"` | `"qcom,canoe-qrd", "qcom,canoe", "qcom,canoep-cdp", "qcom,canoep", "qcom,qrd"` | `<0x295 0x20000 0x294 0x10000 0x294 0x20000 0x1000294 0x10000 0x295 0x10000 0x1000295 0x10000 0x1000294 0x20000 0x1000295 0x20000>` | `<0x0b 0x00>` | 17375 |
| `dtbo_033.dts` | `"Qualcomm Technologies, Inc. Canoe QRD + ST54L + Pandeiro"` | `"qcom,canoe-qrd", "qcom,canoe", "qcom,canoep-cdp", "qcom,canoep", "qcom,qrd"` | `<0x2d3 0x30000 0x2d2 0x30000 0x2e7 0x20000 0x2e7 0x10000>` | `<0x2000b 0x00>` | 16551 |
| `dtbo_034.dts` | `"Qualcomm Technologies, Inc. Canoe QRD + ST54L + Pandeiro"` | `"qcom,canoe-qrd", "qcom,canoe", "qcom,canoep-cdp", "qcom,canoep", "qcom,qrd"` | `<0x295 0x20000 0x294 0x10000 0x294 0x20000 0x1000294 0x10000 0x295 0x10000 0x1000295 0x10000 0x1000294 0x20000 0x1000295 0x20000>` | `<0x2000b 0x00>` | 17524 |
| `dtbo_035.dts` | `"Qualcomm Technologies, Inc. Canoe RCM + Kiwi WLAN + SN300U + Pandeiro"` | `"qcom,canoe-rcm", "qcom,canoe", "qcom,canoep-rcm", "qcom,canoep", "qcom,rcm"` | `<0x2d3 0x30000 0x2d2 0x30000 0x2e7 0x20000 0x2e7 0x10000>` | `<0x30015 0x00>` | 17177 |
| `dtbo_036.dts` | `"Qualcomm Technologies, Inc. Canoe RCM + Kiwi WLAN + SN300U + Pandeiro"` | `"qcom,canoe-rcm", "qcom,canoe", "qcom,canoep-rcm", "qcom,canoep", "qcom,rcm"` | `<0x295 0x20000 0x294 0x10000 0x294 0x20000 0x1000294 0x10000 0x295 0x10000 0x1000295 0x10000 0x1000294 0x20000 0x1000295 0x20000>` | `<0x30015 0x00>` | 18139 |
| `dtbo_037.dts` | `"Qualcomm Technologies, Inc. Canoe RCM + ST54L + Kundu"` | `"qcom,canoe-rcm", "qcom,canoe", "qcom,canoep-rcm", "qcom,canoep", "qcom,rcm"` | `<0x2d3 0x30000 0x2d2 0x30000 0x2e7 0x20000 0x2e7 0x10000>` | `<0x15 0x00>` | 16473 |
| `dtbo_038.dts` | `"Qualcomm Technologies, Inc. Canoe RCM + ST54L + Kundu"` | `"qcom,canoe-rcm", "qcom,canoe", "qcom,canoep-rcm", "qcom,canoep", "qcom,rcm"` | `<0x295 0x20000 0x294 0x10000 0x294 0x20000 0x1000294 0x10000 0x295 0x10000 0x1000295 0x10000 0x1000294 0x20000 0x1000295 0x20000>` | `<0x15 0x00>` | 17434 |
| `dtbo_039.dts` | `"Qualcomm Technologies, Inc. Canoe RCM + ST54L + Pandeiro"` | `"qcom,canoe-rcm", "qcom,canoe", "qcom,canoep-rcm", "qcom,canoep", "qcom,rcm"` | `<0x2d3 0x30000 0x2d2 0x30000 0x2e7 0x20000 0x2e7 0x10000>` | `<0x20015 0x00>` | 16995 |
| `dtbo_040.dts` | `"Qualcomm Technologies, Inc. Canoe RCM + ST54L + Pandeiro"` | `"qcom,canoe-rcm", "qcom,canoe", "qcom,canoep-rcm", "qcom,canoep", "qcom,rcm"` | `<0x295 0x20000 0x294 0x10000 0x294 0x20000 0x1000294 0x10000 0x295 0x10000 0x1000294 0x20000 0x1000295 0x20000>` | `<0x20015 0x00>` | 17956 |
| `dtbo_041.dts` | `"Qualcomm Technologies, Inc. Canoe RCM + ST54L + Pandeiro"` | `"qcom,canoe-rcm", "qcom,canoe", "qcom,canoep-rcm", "qcom,canoep", "qcom,rcm"` | `<0x1000295 0x10000>` | `<0x20015 0x00>` | 8533 |
| `dtbo_042.dts` | `"Qualcomm Technologies, Inc. Canoe RUMI"` | `"qcom,canoe-rumi", "qcom,canoe", "qcom,rumi"` | `<0x294 0x20000 0x294 0x10000>` | `<0x0f 0x00>` | 5116 |
| `dtbo_043.dts` | `"Qualcomm Technologies, Inc. CanoeP HDK + Pandeiro + No L3k"` | `"qcom,canoep-hdk", "qcom,canoep", "qcom,hdk"` | `<0x1000295 0x10000 0x295 0x20000 0x1000295 0x20000 0x295 0x10000>` | `<0x1011f 0x00>` | 16117 |
| `dtbo_044.dts` | `"Qualcomm Technologies, Inc. CanoeP HDK + Pandeiro"` | `"qcom,canoep-hdk", "qcom,canoep", "qcom,hdk"` | `<0x1000295 0x10000 0x295 0x20000 0x1000295 0x20000 0x295 0x10000>` | `<0x1001f 0x00>` | 16799 |
| `dtbo_045.dts` | `"Qualcomm Technologies, Inc. Chora ATP evros"` | `"qcom,chora-atp", "qcom,chora", "qcom,chorap-atp", "qcom,chorap", "qcom,atp"` | `<0x2d4 0x10000 0x2e8 0x10000>` | `<0x10021 0x00>` | 8415 |
| `dtbo_046.dts` | `"Qualcomm Technologies, Inc. Chora ATP + st54l only"` | `"qcom,chora-atp", "qcom,chora", "qcom,chorap-atp", "qcom,chorap", "qcom,atp"` | `<0x2d4 0x10000 0x2e8 0x10000>` | `<0x10121 0x00>` | 8392 |
| `dtbo_047.dts` | `"Qualcomm Technologies, Inc. Chora CDP evros"` | `"qcom,chora-cdp", "qcom,chora", "qcom,chorap-cdp", "qcom,chorap", "qcom,cdp"` | `<0x2d4 0x10000 0x2e8 0x10000>` | `<0x10001 0x00>` | 8609 |
| `dtbo_048.dts` | `"Qualcomm Technologies, Inc. Chora CDP evros + st54l only"` | `"qcom,chora-cdp", "qcom,chora", "qcom,chorap-cdp", "qcom,chorap", "qcom,cdp"` | `<0x2d4 0x10000 0x2e8 0x10000>` | `<0x10101 0x00>` | 8586 |
| `dtbo_049.dts` | `"Qualcomm Technologies, Inc. Chora CDP wcn7750"` | `"qcom,chora-cdp", "qcom,chora", "qcom,chorap-cdp", "qcom,chorap", "qcom,cdp"` | `<0x2d4 0x10000 0x2e8 0x10000>` | `<0x20001 0x00>` | 8584 |
| `dtbo_050.dts` | `"Qualcomm Technologies, Inc. Chora MTP Evros + Bonfish"` | `"qcom,chora-mtp", "qcom,chora", "qcom,chorap-mtp", "qcom,chorap", "qcom,mtp"` | `<0x2d4 0x10000 0x2e8 0x10000>` | `<0x10208 0x00>` | 11325 |
| `dtbo_051.dts` | `"Qualcomm Technologies, Inc. Chora MTP + LCD(Cottid-L)"` | `"qcom,chora-mtp", "qcom,chora", "qcom,chorap-mtp", "qcom,chorap", "qcom,mtp"` | `<0x2d4 0x10000 0x2e8 0x10000>` | `<0x10108 0x00>` | 8405 |
| `dtbo_052.dts` | `"Qualcomm Technologies, Inc. Chora MTP evros"` | `"qcom,chora-mtp", "qcom,chora", "qcom,chorap-mtp", "qcom,chorap", "qcom,mtp"` | `<0x2d4 0x10000 0x2e8 0x10000>` | `<0x10008 0x00>` | 8609 |
| `dtbo_053.dts` | `"Qualcomm Technologies, Inc. Chora MTP evros + st54l only"` | `"qcom,chora-mtp", "qcom,chora", "qcom,chorap-mtp", "qcom,chorap", "qcom,mtp"` | `<0x2d4 0x10000 0x2e8 0x10000>` | `<0x10308 0x00>` | 8586 |
| `dtbo_054.dts` | `"Qualcomm Technologies, Inc. Chora MTP wcn7750 + Bonfish"` | `"qcom,chora-mtp", "qcom,chora", "qcom,chorap-mtp", "qcom,chorap", "qcom,mtp"` | `<0x2d4 0x10000 0x2e8 0x10000>` | `<0x20208 0x00>` | 11358 |
| `dtbo_055.dts` | `"Qualcomm Technologies, Inc. Chora MTP wcn7750"` | `"qcom,chora-mtp", "qcom,chora", "qcom,chorap-mtp", "qcom,chorap", "qcom,mtp"` | `<0x2d4 0x10000 0x2e8 0x10000>` | `<0x20008 0x00>` | 8554 |
| `dtbo_056.dts` | `"Qualcomm Technologies, Inc. Chora QRD Evros + Bonfish"` | `"qcom,chora-qrd", "qcom,chora", "qcom,chorap-qrd", "qcom,chorap", "qcom,qrd"` | `<0x2d4 0x10000 0x2e8 0x10000>` | `<0x1020b 0x00>` | 8514 |
| `dtbo_057.dts` | `"Qualcomm Technologies, Inc. Chora QRD evros"` | `"qcom,chora-qrd", "qcom,chora", "qcom,chorap-qrd", "qcom,chorap", "qcom,qrd"` | `<0x2d4 0x10000 0x2e8 0x10000>` | `<0x1000b 0x00>` | 8552 |
| `dtbo_058.dts` | `"Qualcomm Technologies, Inc. Chora QRD wcn7750 + Bonfish"` | `"qcom,chora-qrd", "qcom,chora", "qcom,chorap-qrd", "qcom,chorap", "qcom,qrd"` | `<0x2d4 0x10000 0x2e8 0x10000>` | `<0x2020b 0x00>` | 8630 |
| `dtbo_059.dts` | `"Qualcomm Technologies, Inc. Chora QRD wcn7750"` | `"qcom,chora-qrd", "qcom,chora", "qcom,chorap-qrd", "qcom,chorap", "qcom,qrd"` | `<0x2d4 0x10000 0x2e8 0x10000>` | `<0x2000b 0x00>` | 8512 |
| `dtbo_060.dts` | `"Qualcomm Technologies, Inc. Chora RCM evros"` | `"qcom,chora-rcm", "qcom,chora", "qcom,chorap-rcm", "qcom,chorap", "qcom,rcm"` | `<0x2d4 0x10000 0x2e8 0x10000>` | `<0x10015 0x00>` | 8471 |
| `dtbo_061.dts` | `"Qualcomm Technologies, Inc. Chora RCM evros + st54l only"` | `"qcom,chora-rcm", "qcom,chora", "qcom,chorap-rcm", "qcom,chorap", "qcom,rcm"` | `<0x2d4 0x10000 0x2e8 0x10000>` | `<0x10115 0x00>` | 8448 |
| `dtbo_062.dts` | `"Qualcomm Technologies, Inc. Chora RCM wcn7750"` | `"qcom,chora-rcm", "qcom,chora", "qcom,chorap-rcm", "qcom,chorap", "qcom,rcm"` | `<0x2d4 0x10000 0x2e8 0x10000>` | `<0x20015 0x00>` | 8552 |
| `dtbo_063.dts` | `"Qualcomm Technologies, Inc. Chora Rumi"` | `"qcom,chora-rumi", "qcom,chora", "qcom,rumi"` | `<0x2d4 0x10000>` | `<0x0f 0x00>` | 2654 |
| `dtbo_064.dts` | `"Pico. swan-dvt"` | `"qcom,canoe-qrd", "qcom,canoe", "qcom,canoep-cdp", "qcom,canoep", "qcom,qrd"` | `<0x295 0x20000 0x294 0x10000 0x294 0x20000 0x1000294 0x10000 0x295 0x10000 0x1000295 0x10000 0x1000294 0x20000 0x1000295 0x20000>` | `<0x0b 0x08>` | 20260 |
| `dtbo_065.dts` | `"Pico. swan-dvt-pega"` | `"qcom,canoe-qrd", "qcom,canoe", "qcom,canoep-cdp", "qcom,canoep", "qcom,qrd"` | `<0x295 0x20000 0x294 0x10000 0x294 0x20000 0x1000294 0x10000 0x295 0x10000 0x1000295 0x10000 0x1000294 0x20000 0x1000295 0x20000>` | `<0x0b 0x09>` | 20391 |
| `dtbo_066.dts` | `"Pico. swan-dvt2"` | `"qcom,canoe-qrd", "qcom,canoe", "qcom,canoep-cdp", "qcom,canoep", "qcom,qrd"` | `<0x295 0x20000 0x294 0x10000 0x294 0x20000 0x1000294 0x10000 0x295 0x10000 0x1000295 0x10000 0x1000294 0x20000 0x1000295 0x20000>` | `<0x0b 0x0a>` | 20533 |
| `dtbo_067.dts` | `"Pico. swan-evb-b"` | `"qcom,canoe-qrd", "qcom,canoe", "qcom,canoep-cdp", "qcom,canoep", "qcom,qrd"` | `<0x295 0x20000 0x294 0x10000 0x294 0x20000 0x1000294 0x10000 0x295 0x10000 0x1000295 0x10000 0x1000294 0x20000 0x1000295 0x20000>` | `<0x0b 0x02>` | 20301 |
| `dtbo_068.dts` | `"Pico. swan-evb"` | `"qcom,canoe-qrd", "qcom,canoe", "qcom,canoep-cdp", "qcom,canoep", "qcom,qrd"` | `<0x295 0x20000 0x294 0x10000 0x294 0x20000 0x1000294 0x10000 0x295 0x10000 0x1000295 0x10000 0x1000294 0x20000 0x1000295 0x20000>` | `<0x0b 0x01>` | 29024 |
| `dtbo_069.dts` | `"Pico. swan-evt"` | `"qcom,canoe-qrd", "qcom,canoe", "qcom,canoep-cdp", "qcom,canoep", "qcom,qrd"` | `<0x295 0x20000 0x294 0x10000 0x294 0x20000 0x1000294 0x10000 0x295 0x10000 0x1000295 0x10000 0x1000294 0x20000 0x1000295 0x20000>` | `<0x0b 0x05>` | 20068 |
| `dtbo_070.dts` | `"Pico. swan-pega-haps"` | `"qcom,canoe-qrd", "qcom,canoe", "qcom,canoep-cdp", "qcom,canoep", "qcom,qrd"` | `<0x295 0x20000 0x294 0x10000 0x294 0x20000 0x1000294 0x10000 0x295 0x10000 0x1000295 0x10000 0x1000294 0x20000 0x1000295 0x20000>` | `<0x0b 0x06>` | 20060 |
| `dtbo_071.dts` | `"Pico. swan-pega"` | `"qcom,canoe-qrd", "qcom,canoe", "qcom,canoep-cdp", "qcom,canoep", "qcom,qrd"` | `<0x295 0x20000 0x294 0x10000 0x294 0x20000 0x1000294 0x10000 0x295 0x10000 0x1000295 0x10000 0x1000294 0x20000 0x1000295 0x20000>` | `<0x0b 0x07>` | 20060 |
| `dtbo_072.dts` | `"Pico. swan-p1-gy"` | `"qcom,canoe-qrd", "qcom,canoe", "qcom,canoep-cdp", "qcom,canoep", "qcom,qrd"` | `<0x295 0x20000 0x294 0x10000 0x294 0x20000 0x1000294 0x10000 0x295 0x10000 0x1000295 0x10000 0x1000294 0x20000 0x1000295 0x20000>` | `<0x0b 0x03>` | 20351 |
| `dtbo_073.dts` | `"Pico. swan-p1-sl"` | `"qcom,canoe-qrd", "qcom,canoe", "qcom,canoep-cdp", "qcom,canoep", "qcom,qrd"` | `<0x295 0x20000 0x294 0x10000 0x294 0x20000 0x1000294 0x10000 0x295 0x10000 0x1000295 0x10000 0x1000294 0x20000 0x1000295 0x20000>` | `<0x0b 0x04>` | 20029 |
| `dtbo_074.dts` | `"Pico. swan-pvt"` | `"qcom,canoe-qrd", "qcom,canoe", "qcom,canoep-cdp", "qcom,canoep", "qcom,qrd"` | `<0x295 0x20000 0x294 0x10000 0x294 0x20000 0x1000294 0x10000 0x295 0x10000 0x1000295 0x10000 0x1000294 0x20000 0x1000295 0x20000>` | `<0x0b 0x0b>` | 20541 |
| `dtbo_075.dts` | `"Pico. swan-rsv1"` | `"qcom,canoe-qrd", "qcom,canoe", "qcom,canoep-cdp", "qcom,canoep", "qcom,qrd"` | `<0x295 0x20000 0x294 0x10000 0x294 0x20000 0x1000294 0x10000 0x295 0x10000 0x1000295 0x10000 0x1000294 0x20000 0x1000295 0x20000>` | `<0x0b 0x0c>` | 20549 |
| `dtbo_076.dts` | `"Pico. swan-rsv2"` | `"qcom,canoe-qrd", "qcom,canoe", "qcom,canoep-cdp", "qcom,canoep", "qcom,qrd"` | `<0x295 0x20000 0x294 0x10000 0x294 0x20000 0x1000294 0x10000 0x295 0x10000 0x1000295 0x10000 0x1000294 0x20000 0x1000295 0x20000>` | `<0x0b 0x0d>` | 20557 |
| `vendor_boot_000.dts` | `"Qualcomm Technologies, Inc. Alor Interposer"` | `"qcom,alor"` | `<0x2c0 0x10000>` | `<0x00 0x00>` | 27126 |
| `vendor_boot_001.dts` | `"Qualcomm Technologies, Inc. Alor Interposer"` | `"qcom,alor"` | `<0x10002c0 0x10000>` | `<0x00 0x00>` | 26616 |
| `vendor_boot_002.dts` | `"Qualcomm Technologies, Inc. Alor Interposer v2 SoC"` | `"qcom,alor"` | `<0x2c0 0x20000>` | `<0x00 0x00>` | 27719 |
| `vendor_boot_003.dts` | `"Qualcomm Technologies, Inc. Alor Interposer v2 SoC"` | `"qcom,alor"` | `<0x10002c0 0x20000>` | `<0x00 0x00>` | 26643 |
| `vendor_boot_004.dts` | `"Qualcomm Technologies, Inc. Alor XR SoC"` | `"qcom,alor"` | `<0x2ad 0x10000>` | `<0x00 0x00>` | 26046 |
| `vendor_boot_005.dts` | `"Qualcomm Technologies, Inc. Alor SoC"` | `"qcom,alor"` | `<0x2ad 0x10000>` | `<0x00 0x00>` | 26046 |
| `vendor_boot_006.dts` | `"Qualcomm Technologies, Inc. AlorP SoC"` | `"qcom,alorp"` | `<0x2d7 0x10000>` | `<0x00 0x00>` | 25883 |
| `vendor_boot_007.dts` | `"Qualcomm Technologies, Inc. Canoe Alt. Thermal Profile v2 SoC"` | `"qcom,canoe"` | `<0x1000294 0x20000>` | `<0x00 0x00>` | 28032 |
| `vendor_boot_008.dts` | `"Qualcomm Technologies, Inc. Canoe Alt. Thermal Profile SoC"` | `"qcom,canoe"` | `<0x1000294 0x10000>` | `<0x00 0x00>` | 27448 |
| `vendor_boot_009.dts` | `"Qualcomm Technologies, Inc. Canoe v2 SoC"` | `"qcom,canoe"` | `<0x294 0x20000>` | `<0x00 0x00>` | 28031 |
| `vendor_boot_010.dts` | `"Qualcomm Technologies, Inc. Canoe SoC"` | `"qcom,canoe"` | `<0x294 0x10000>` | `<0x00 0x00>` | 27448 |
| `vendor_boot_011.dts` | `"Qualcomm Technologies, Inc. CanoeP SG v2 SoC"` | `"qcom,canoep"` | `<0x2e7 0x20000>` | `<0x00 0x00>` | 25047 |
| `vendor_boot_012.dts` | `"Qualcomm Technologies, Inc. CanoeP SG SoC"` | `"qcom,canoep"` | `<0x2e7 0x10000>` | `<0x00 0x00>` | 24454 |
| `vendor_boot_013.dts` | `"Qualcomm Technologies, Inc. CanoeP Alt. Thermal Profile v2 SoC"` | `"qcom,canoep"` | `<0x1010295 0x20000>` | `<0x00 0x00>` | 25973 |
| `vendor_boot_014.dts` | `"Qualcomm Technologies, Inc. CanoeP Alt. Thermal Profile SoC"` | `"qcom,canoep"` | `<0x1010295 0x10000>` | `<0x00 0x00>` | 25955 |
| `vendor_boot_015.dts` | `"Qualcomm Technologies, Inc. CanoeP v2 SoC"` | `"qcom,canoep"` | `<0x295 0x20000>` | `<0x00 0x00>` | 28022 |
| `vendor_boot_016.dts` | `"Qualcomm Technologies, Inc. CanoeP SoC"` | `"qcom,canoep"` | `<0x295 0x10000>` | `<0x00 0x00>` | 27439 |
| `vendor_boot_017.dts` | `"Qualcomm Technologies, Inc. Chora SoC"` | `"qcom,chora"` | `<0x2d4 0x10000>` | `<0x00 0x00>` | 14525 |
| `vendor_boot_018.dts` | `"Qualcomm Technologies, Inc. ChoraP SoC"` | `"qcom,chorap"` | `<0x2e8 0x10000>` | `<0x00 0x00>` | 14370 |
| `vendor_boot_019.dts` | `"Qualcomm Technologies, Inc. Whale SoC"` | `"qcom,whale"` | `<0x2d2 0x30000>` | `<0x00 0x00>` | 24542 |
| `vendor_boot_020.dts` | `"Qualcomm Technologies, Inc. WhaleP SoC"` | `"qcom,whalep"` | `<0x2d3 0x30000>` | `<0x00 0x00>` | 24542 |

## compatible 厂商前缀统计

| 前缀 | 次数 |
|---|---:|
| `qcom` | 568 |
| `bytedance` | 28 |
| `arm` | 25 |
| `bd` | 6 |
| `st` | 4 |
| `goodix` | 2 |
| `awinic` | 2 |
| `pico` | 2 |
| `copro` | 2 |
| `linux` | 2 |
| `onnn` | 1 |
| `slim217` | 1 |
| `lt` | 1 |
| `focaltech` | 1 |
| `adi` | 1 |
| `google` | 1 |
| `snps` | 1 |

## 全部 compatible（按出现次数）

<details><summary>展开</summary>

| compatible | 次数 |
|---|---:|
| `arm,primecell` | 3270 |
| `qcom,msm-cdc-pinctrl` | 1550 |
| `qcom,spmi-pmic` | 1338 |
| `qcom,rpmh-vrm-regulator` | 1327 |
| `qcom,audio-ref-clk` | 1178 |
| `qcom,spmi-sdam` | 1116 |
| `qcom,coresight-tpdm` | 1105 |
| `qcom,spmi-temp-alarm` | 945 |
| `arm,coresight-cti` | 790 |
| `qcom,pmic-ecid` | 594 |
| `qcom,i2c-geni` | 510 |
| `qcom,swr-mstr` | 380 |
| `qcom,spi-geni` | 380 |
| `syscon` | 341 |
| `qcom,fastrpc-compute-cb` | 299 |
| `qcom,bcm-voter` | 289 |
| `shared-dma-pool` | 288 |
| `qcom,rpmh-arc-regulator` | 239 |
| `qcom,coresight-uetm` | 228 |
| `qcom,memlat-mon` | 225 |
| `qti-regulator-fixed` | 212 |
| `qcom,dsi-display` | 208 |
| `qcom,wb-display` | 208 |
| `qcom,qsmmuv500-tbu` | 201 |
| `qcom,qtb500` | 201 |
| `qcom,cam-i2c-sensor` | 196 |
| `arm,coresight-static-funnel` | 192 |
| `bytedance,virt-tty` | 182 |
| `qcom,pmh0110-gpio` | 180 |
| `qcom,msm-cvp,context-bank` | 175 |
| `arm,coresight-dynamic-funnel` | 172 |
| `qcom,geni-i3c` | 161 |
| `arm,coresight-dummy-source` | 160 |
| `qcom,wcd939x-slave` | 152 |
| `qcom,wcd9378-slave` | 152 |
| `qcom,wcd937x-slave` | 152 |
| `arm,armv8` | 152 |
| `qcom,iommu-debug-usecase` | 147 |
| `fixed-clock` | 146 |
| `qcom,memshare-peripheral` | 143 |
| `qcom,tsens-v2` | 137 |
| `qcom,pmih010x-swr-haptics` | 129 |
| `arm,embedded-trace-extension` | 128 |
| `qcom,bcl-v5` | 121 |
| `qcom,pm8350c-pwm` | 120 |
| `qcom,coresight-tpda` | 116 |
| `qcom,camera-flash` | 110 |
| `qcom,pm8550vs-gpio` | 108 |
| `qcom,wsa884x` | 106 |
| `qcom,wsa884x_2` | 106 |
| `qcom,dcvs-path` | 103 |
| `qcom,lpass-cdc` | 95 |
| `qcom,lpass-cdc-clk-rsc-mngr` | 95 |
| `qcom,lpass-bt-swr` | 95 |
| `qcom,cam-sensor` | 94 |
| `qcom,geni-se-qup` | 93 |
| `qcom,smp2p` | 88 |
| `qcom,i2c-pmic` | 87 |
| `qcom,coresight-remote-etm` | 87 |
| `qcom,coresight-qmi` | 87 |
| `qcom,amoled-ecm` | 83 |
| `qcom,csiphy` | 83 |
| `qcom,amoled-regulator` | 78 |
| `arm,scmi-shmem` | 78 |
| `qcom,coresight-static-tpdm` | 78 |
| `qcom,gpi-dma` | 77 |
| `qcom,lpass-cdc-rx-macro` | 76 |
| `qcom,lpass-cdc-wsa-macro` | 76 |
| `qcom,lpass-cdc-wsa2-macro` | 76 |
| `qcom,lpass-cdc-va-macro` | 76 |
| `qcom,lpass-cdc-tx-macro` | 76 |
| `qcom,wcd939x-codec` | 76 |
| `qcom,wcd9378-codec` | 76 |
| `qcom,wcd937x-codec` | 76 |
| `qcom,pmk8350-pwrkey` | 75 |
| `qcom,pmk8350-resin` | 75 |
| `qcom,pmk8350-rtc` | 75 |
| `qcom,pmk8550-pwm` | 75 |
| `qcom,spmi-flash-led` | 75 |
| `qcom,pmic-pon-log` | 75 |
| `qcom,regulator-ocp-notifier` | 75 |
| `qcom,reboot-reason` | 75 |
| `qcom,pmic-eusb2-repeater` | 75 |
| `qcom,msm-bcl-soc` | 75 |
| `qcom,msm-cam-smmu-cb` | 75 |
| `qcom,cam-rt-cdm2_2` | 75 |
| `gpio-keys` | 74 |
| `usb-c-connector` | 74 |
| `simple-bus` | 74 |
| `qcom,pm8550ve-gpio` | 72 |
| `qcom,msm-hw-fence` | 71 |
| `qcom,btfmswr_slave` | 71 |
| `qcom,msm-cvp,bus` | 70 |
| `qcom,cam-i2c-eeprom` | 68 |
| `qcom,csiphy-v2.4.0` | 68 |
| `qcom,cnss-vendor-wlan-wonder` | 66 |
| `qcom,dsi-ctrl-hfi-hw-v2.10` | 66 |
| `qcom,dsi-hfi-phy-v7.2` | 66 |
| `bytedance,copro-ipc` | 65 |
| `qcom,smp2p-test` | 64 |
| `qcom,rpmh-xob-regulator` | 64 |
| `qcom,msm-hfi-core` | 63 |
| `qcom,pmih010x-gpio` | 63 |
| `qcom,dcvs-hw` | 63 |
| `qcom,memlat-grp` | 63 |
| `arm,coresight-tmc` | 63 |
| `qcom,cnss-peach` | 61 |
| `qcom,cnss-direct-link` | 61 |
| `domain-idle-state` | 61 |
| `qcom,lpm-cluster-dev` | 59 |
| `qcom,pmd802x-gpio` | 58 |
| `qcom,pmr735d-gpio` | 57 |
| `qcom,cpucp-v2` | 57 |
| `st,fts` | 56 |
| `qcom,ufs-phy-qmp-v4-canoe` | 56 |
| `qcom,smmu_sde_unsec` | 54 |
| `qcom,smmu_sde_sec` | 54 |
| `qcom,pwm-lpg` | 54 |
| `operating-points-v2` | 54 |
| `qcom,actuator` | 52 |
| `qcom,eeprom` | 52 |
| `bd,fw_norflash` | 52 |
| `qcom,hv-haptics` | 50 |
| `qcom,smmu-kgsl-cb` | 49 |
| `arm,idle-state` | 46 |
| `qcom,pmk8350-pon` | 45 |
| `qcom,pmk8850-gpio` | 45 |
| `qcom,pmk8850-pwm` | 45 |
| `qcom,spmi-adc5-gen4` | 45 |
| `qcom,power-telemetry` | 45 |
| `qcom,vadj` | 45 |
| `qcom,btl` | 45 |
| `qcom,power-telemetry-data-share` | 45 |
| `qcom,pmh0101-gpio` | 45 |
| `qcom,pmh0101-pwm` | 45 |
| `qcom,pmh0101-bcl-v5` | 45 |
| `qcom,pmh0101-flash-led` | 45 |
| `qcom,pmh0104-gpio` | 45 |
| `qcom,csid1080` | 45 |
| `qcom,mc_tfe1080` | 45 |
| `qcom,cam-tpg104` | 45 |
| `qcom,peach-bt` | 44 |
| `qcom,spi-cnss` | 44 |
| `qcom,canoep` | 44 |
| `st,st54spi_gpio` | 43 |
| `qcom,ois` | 42 |
| `qcom,cam-i2c-actuator` | 42 |
| `qcom,gh-large-dmabuf-test` | 42 |
| `qcom,rpmh-rsc` | 42 |
| `qcom,qcedev,context-bank` | 42 |
| `qcom,qti-pmic-glink` | 42 |
| `qcom,coresight-csr` | 42 |
| `qcom,qsmmu-v500` | 42 |
| `qcom,canoe` | 41 |
| `qcom,ipcc` | 40 |
| `mmio-sram` | 40 |
| `arm,scmi` | 40 |
| `qcom,cam-res-mgr` | 39 |
| `bytedance,copro-virtio` | 39 |
| `cache` | 38 |
| `qcom,pdp-log` | 38 |
| `qcom,bwmon4` | 38 |
| `qcom,lmh-stats` | 38 |
| `qcom,thermal-hw-trip` | 38 |
| `qcom,cci` | 38 |
| `qcom,dsi-ctrl-hw-v2.10` | 38 |
| `qcom,dsi-phy-v7.2` | 38 |
| `st,st21nfc` | 37 |
| `qcom,fastrpc` | 36 |
| `qcom,msm-cvp` | 35 |
| `qcom,msm-cvp,mem-cdsp` | 35 |
| `qcom,msm-cvp,ipclite` | 35 |
| `qcom,sde-kms-hfi` | 33 |
| `arm,smmu-pmu` | 32 |
| `qcom,canoe-cvp` | 31 |
| `qcom,pm8998-pon` | 30 |
| `qcom,pmk8550-gpio` | 30 |
| `qcom,spmi-adc5-gen3` | 30 |
| `qcom,csid-lite1080` | 30 |
| `qcom,vfe-lite1080` | 30 |
| `qcom,cam-icp_v2_1` | 30 |
| `qcom,msm-geni-serial-hs` | 29 |
| `qcom,canoep-cdp` | 27 |
| `qcom,qrd` | 26 |
| `bytedance,low_speed_fpga` | 26 |
| `qcom,qrtr-gunyah` | 26 |
| `qcom,alor` | 25 |
| `qcom,qpnp-vibrator-ldo` | 25 |
| `qcom,simple-sdca-amp` | 25 |
| `adi,max98388` | 24 |
| `arm,coresight-static-replicator` | 24 |
| `arm,coresight-etm4x-sysreg` | 24 |
| `onnn,redriver` | 21 |
| `qcom,scm` | 21 |
| `qcom,smcinvoke` | 21 |
| `qcom,mem-object` | 21 |
| `qcom,tee-shared-memory-bridge` | 21 |
| `qcom,cmd-db` | 21 |
| `qcom,smem` | 21 |
| `qcom,mem-offline` | 21 |
| `arm,psci-1.0` | 21 |
| `qcom,pdc` | 21 |
| `qcom,tcsr-mutex` | 21 |
| `qcom,aoss-qmp` | 21 |
| `qcom,qmp-mbox` | 21 |
| `qcom,tmecom-qmp-client` | 21 |
| `qcom,smp2p-sleepstate` | 21 |
| `qcom,glink` | 21 |
| `qcom,tlmm-vm-mem-access` | 21 |
| `qcom,tlmm-vm-test` | 21 |
| `qcom,bam-v1.7.0` | 21 |
| `qcom,slim-ngd-v1.5.0` | 21 |
| `arm,gic-v3` | 21 |
| `arm,gic-v3-its` | 21 |
| `arm,armv7-timer-mem` | 21 |
| `qcom,msm-watchdog` | 21 |
| `qcom,tz-log` | 21 |
| `qcom,msm-eud` | 21 |
| `qcom,gic-intr-routing` | 21 |
| `qcom,hdcp` | 21 |
| `qcom,secure-buffer` | 21 |
| `qcom,mem-buf` | 21 |
| `smmu-proxy-sender` | 21 |
| `qcom,seccamtest` | 21 |
| `qcom,mem-buf-msgq` | 21 |
| `arm,armv8-timer` | 21 |
| `qcom,dcvs-fp` | 21 |
| `qcom,msm-imem` | 21 |
| `qcom,msm-imem-mem_dump_table` | 21 |
| `qcom,msm-imem-restart_reason` | 21 |
| `qcom,msm-imem-dload-type` | 21 |
| `qcom,msm-imem-boot_stats` | 21 |
| `qcom,msm-imem-kaslr_offset` | 21 |
| `qcom,pil-reloc-info` | 21 |
| `qcom,msm-imem-pil-disable-timeout` | 21 |
| `qcom,msm-imem-diag-dload` | 21 |
| `qcom,msm-imem-mss-dsm` | 21 |
| `qcom,msm-imem-gpu-dump-skip` | 21 |
| `qcom,sys-pm-violators` | 21 |
| `qcom,rpmh-stats-v4` | 21 |
| `qcom,qcedev` | 21 |
| `qcom,trng` | 21 |
| `qcom,adsp-sleepmon` | 21 |
| `qcom,msm-adsprpc-mem-region` | 21 |
| `qcom,memshare` | 21 |
| `qcom,glinkpkt` | 21 |
| `qcom,battery-charger` | 21 |
| `qcom,ucsi-glink` | 21 |
| `qcom,altmode-glink` | 21 |
| `qcom,battery-debug` | 21 |
| `qcom,charger-ulog-glink` | 21 |
| `qcom,pmic-glink-debug` | 21 |
| `qcom,glink-adc` | 21 |
| `qcom,cpu-vendor-hooks` | 21 |
| `qcom,ufshc` | 21 |
| `qcom,sharedmem-uio` | 21 |
| `arm,armv8-pmuv3` | 21 |
| `google,debug-kinfo` | 21 |
| `qcom,minidump` | 21 |
| `qcom,va-minidump` | 21 |
| `qcom,ramoops` | 21 |
| `qcom,mpm2-sleep-counter` | 21 |
| `qcom,logbuf-vendor-hooks` | 21 |
| `qcom,mem-prot-pool` | 21 |
| `qcom,gh-qtmr` | 21 |
| `qcom,cpucp-log` | 21 |
| `qcom,pmu` | 21 |
| `qcom,dcvs` | 21 |
| `qcom,memlat` | 21 |
| `qcom,bwmon5` | 21 |
| `qcom,qfprom` | 21 |
| `qcom,sdhci-msm-v5` | 21 |
| `qcom,gh-panic-notifier` | 21 |
| `qcom,dmesg-dump` | 21 |
| `arm,coresight-stm` | 21 |
| `arm,coresight-dummy-sink` | 21 |
| `qcom,coresight-secure-etr` | 21 |
| `qcom,dcc-v2` | 21 |
| `qcom,mem-dump` | 21 |
| `qcom,dma-heaps` | 21 |
| `qcom,geni-debug-uart` | 21 |
| `qcom,dwc-usb3-msm` | 21 |
| `snps,dwc3` | 21 |
| `qcom,usb-audio-qmi-dev` | 21 |
| `qcom,adreno-smmu` | 21 |
| `qcom,iommu-dma` | 21 |
| `qcom,iommu-debug-test` | 21 |
| `qcom,thermal-pause` | 21 |
| `qcom,cpu-hotplug` | 21 |
| `qcom,devfreq-cdev` | 21 |
| `qcom,cpufreq-cdev` | 21 |
| `qcom,qmi-cooling-devices` | 21 |
| `qcom,userspace-cooling-devices` | 21 |
| `qcom,limits-stat` | 21 |
| `qcom,qmi-sensors` | 21 |
| `qcom,ipcc-self-ping` | 21 |
| `qcom,smp2p-interrupt-rdbg-2-out` | 21 |
| `qcom,smp2p-interrupt-rdbg-2-in` | 21 |
| `qcom,sde-kms` | 21 |
| `goodix,gt9916S` | 20 |
| `qcom,chora` | 20 |
| `st,fts2` | 19 |
| `qcom,chorap` | 19 |
| `qcom,show-resume-irqs` | 19 |
| `qcom,scid-heuristics` | 19 |
| `qcom,slc-perfmon` | 19 |
| `qcom,rpmh-pbs-regulator` | 19 |
| `qcom,disp-crm-v3` | 19 |
| `qcom,cam-crm-v3` | 19 |
| `qcom,pcie-crm-v3` | 19 |
| `qcom,pcie-pdc` | 19 |
| `qcom,cpuss-sleep-stats-v6` | 19 |
| `qcom,canoe-dispcc_mx` | 19 |
| `qcom,canoe-gx_clkctl` | 19 |
| `qcom,canoe-tcsrcc` | 19 |
| `qcom,canoe-spmi-pmic-arb` | 19 |
| `qcom,spmi-pmic-arb-debug-v8` | 19 |
| `qcom,qrtr-mhi` | 19 |
| `qcom,gpr` | 19 |
| `qcom,spf_core` | 19 |
| `qcom,audio-pkt` | 19 |
| `qcom,audio_prm` | 19 |
| `qcom,msm-cdsprm-rpmsg` | 19 |
| `qcom,msm-cdsp-rm` | 19 |
| `qcom,msm-sps-4k` | 19 |
| `qcom,cpucp_fast` | 19 |
| `qcom,mpam` | 19 |
| `qcom,cpu-mpam` | 19 |
| `qcom,platform-mpam` | 19 |
| `qcom,mpam-msc` | 19 |
| `qcom,slc-mpam` | 19 |
| `qcom,mpam-slc` | 19 |
| `qcom,llcc-pmu-ver3` | 19 |
| `qcom,wcd939x-i2c` | 19 |
| `qcom,usb-m31-eusb2-phy` | 19 |
| `qcom,usb-ssphy-qmp-dp-combo` | 19 |
| `qcom,ddr-cooling-device` | 19 |
| `qcom,pci-msm` | 19 |
| `qcom,gclk` | 19 |
| `qcom,smp2p-interrupt-rdbg-5-out` | 19 |
| `qcom,smp2p-interrupt-rdbg-5-in` | 19 |
| `qcom,vidc,cb-ns-pxl` | 19 |
| `qcom,vidc,cb-ns` | 19 |
| `qcom,vidc,cb-sec-non-pxl` | 19 |
| `qcom,vidc,cb-sec-bitstream` | 19 |
| `qcom,vidc,cb-sec-pxl` | 19 |
| `qcom,ipclite` | 19 |
| `qcom,msm-stub-codec` | 19 |
| `qcom,audio-pkt-core-platform` | 19 |
| `qcom,adsp-loader` | 19 |
| `qcom,adsp-notify` | 19 |
| `qcom,spf-core-platform` | 19 |
| `qcom,msm-audio-ion` | 19 |
| `qcom,msm-audio-ion-cma` | 19 |
| `qcom,lpi-pinctrl` | 19 |
| `qcom,canoe-asoc-snd` | 19 |
| `qcom,msm-ext-disp` | 19 |
| `qcom,msm-ext-disp-audio-codec-rx` | 19 |
| `qcom,msm-hdcp` | 19 |
| `qcom,dp-pll-3nm-v1` | 19 |
| `qcom,dp-display` | 19 |
| `qcom,sde-cesta` | 19 |
| `qcom,pmxr2230-gpio` | 18 |
| `qcom,pmxr2230-pwm` | 18 |
| `qcom,tri-led` | 18 |
| `qcom,pmxr2230-flash-led` | 18 |
| `qcom,pm8350c-flash-led` | 18 |
| `qcom,pm8550-bcl-v5` | 18 |
| `qcom,pmr735b-gpio` | 18 |
| `qcom,ufs-phy-qmp-v4-crow` | 18 |
| `qcom,sn-nci` | 17 |
| `qcom,canoe-qrd` | 17 |
| `qcom,kgsl-3d0` | 17 |
| `qcom,kgsl-smmu-v2` | 17 |
| `qcom,gen8-gmu` | 17 |
| `qcom,pmiv010x-gpio` | 16 |
| `qcom,pmiv010x-bcl-v5` | 16 |
| `arm,sdei-1.0` | 16 |
| `qcom,canoe-pdc` | 16 |
| `qcom,qsee-ipc-irq-bridge` | 16 |
| `qcom,canoe-tlmm` | 16 |
| `qcom,canoe-rpmh-clk` | 16 |
| `qcom,canoe-pcie-pdc` | 16 |
| `qcom,sys-pm-canoe` | 16 |
| `qcom,fdcvs` | 16 |
| `qcom,lpmm` | 16 |
| `qcom,canoe-cambistmclkcc` | 16 |
| `qcom,canoe-gcc` | 16 |
| `qcom,canoe-debugcc` | 16 |
| `qcom,canoe-clk_virt` | 16 |
| `qcom,canoe-mc_virt` | 16 |
| `qcom,canoe-cnoc_cfg` | 16 |
| `qcom,canoe-cnoc_main` | 16 |
| `qcom,canoe-system_noc` | 16 |
| `qcom,canoe-pcie_anoc` | 16 |
| `qcom,canoe-aggre_noc` | 16 |
| `qcom,canoe-mmss_noc` | 16 |
| `qcom,canoe-gem_noc` | 16 |
| `qcom,canoe-nsp_noc` | 16 |
| `qcom,canoe-lpass_ag_noc` | 16 |
| `qcom,canoe-lpass_lpiaon_noc` | 16 |
| `qcom,canoe-lpass_lpicx_noc` | 16 |
| `qcom,spmi-pmic-err-debug` | 16 |
| `qcom,canoe-soccp-pas` | 16 |
| `qcom,canoe-adsp-pas` | 16 |
| `qcom,canoe-cdsp-pas` | 16 |
| `qcom,sdei` | 16 |
| `qcom,microdump-modem` | 16 |
| `qcom,gh-rm-booster` | 16 |
| `qcom,cpuss-telemetry` | 16 |
| `qcom,canoe-qfprom` | 16 |
| `qcom,cache-allocation-canoe` | 16 |
| `qcom,qspi-geni` | 16 |
| `qcom,m31-eusb2-phy` | 16 |
| `qcom,canoe-qmp-usb3-dp-phy` | 16 |
| `qcom,kryo` | 16 |
| `qcom,cdp` | 15 |
| `qcom,gpu-pwrlevels-bins` | 15 |
| `qcom,cam-req-mgr` | 15 |
| `qcom,cam-sync` | 15 |
| `qcom,msm-cam-smmu` | 15 |
| `qcom,cam-cpas` | 15 |
| `qcom,cam-cdm-intf` | 15 |
| `qcom,cam-isp` | 15 |
| `qcom,cam-icp0` | 15 |
| `qcom,cam-icp1` | 15 |
| `qcom,cam-ipe680` | 15 |
| `qcom,cam-ofe` | 15 |
| `qcom,cam-jpeg` | 15 |
| `qcom,cam_jpeg_enc_780` | 15 |
| `qcom,cam_jpeg_dma_780` | 15 |
| `qcom,csiphy-v2.4.1` | 15 |
| `rtc6226` | 14 |
| `qcom,rcm` | 14 |
| `qcom,canoe-dispcc` | 14 |
| `qcom,canoe-camcc` | 14 |
| `qcom,canoe-evacc` | 14 |
| `qcom,canoe-gpucc` | 14 |
| `qcom,gpu-mempools` | 14 |
| `qcom,alorp` | 13 |
| `qcom,wcn7750-bt` | 13 |
| `bytedance,sta_host` | 13 |
| `bytedance,sta-kb` | 13 |
| `bytedance,sta-tp` | 13 |
| `bytedance,crownkey` | 13 |
| `bytedance,led-vst` | 13 |
| `bytedance,copro-ts` | 13 |
| `awinic,aw210xx_led` | 13 |
| `pico,byte_ls_controller` | 13 |
| `qcom,switch-i2c` | 13 |
| `qcom,pci-msi` | 13 |
| `bytedance,copro-platform` | 13 |
| `bytedance,copro-lite_queue` | 13 |
| `bytedance,lite-ipc` | 13 |
| `bytedance,copro-mesh_transfer` | 13 |
| `bytedance,cboot` | 13 |
| `bytedance,rmtfs` | 13 |
| `bytedance,nv` | 13 |
| `bytedance,copro-ramdump` | 13 |
| `bytedance,copro-reset` | 13 |
| `bytedance,copro-themal` | 13 |
| `copro,thermal-array` | 13 |
| `bytedance,copro-pm` | 13 |
| `bytedance,copro-sensor` | 13 |
| `bytedance,copro-als` | 13 |
| `copro,boot-spi` | 13 |
| `linux,ls-fpga-manager` | 13 |
| `linux,fiber-cable-manager` | 13 |
| `hmd_power_manager` | 13 |
| `bytedance,usb-c` | 13 |
| `bytedance,oem-glink` | 13 |
| `virtual_sensor` | 13 |
| `ipa_sensor` | 13 |
| `mcu_thermal_sensor` | 13 |
| `pwm-tach-fan` | 13 |
| `bytedance,vivid` | 13 |
| `bytedance,vivid-thermal-hub` | 13 |
| `bd,lt7911` | 13 |
| `pico,cam-offlinelog` | 13 |
| `qcom,pm8550-gpio` | 12 |
| `qcom,pm8550-flash-led` | 12 |
| `qcom,qti-pm8350c-flash-led` | 12 |
| `qcom,wcn7750` | 12 |
| `qcom,icnss-direct-link` | 12 |
| `qcom,mtp` | 12 |
| `qcom,wcn6450-bt` | 12 |
| `qcom,wcn6450` | 12 |
| `qcom,lcdb-pm7325b` | 12 |
| `qcom,pm7325b-spmi-wled` | 12 |
| `qcom,gpu-coresight-cx` | 12 |
| `qcom,gpu-coresight-gx` | 12 |
| `qcom,qpace` | 12 |
| `qcom,canoe-spss-pas` | 12 |
| `qcom,spcom` | 12 |
| `qcom,spss-utils` | 12 |
| `qcom,canoe-llcc` | 12 |
| `qcom,canoe-cdp` | 10 |
| `qcom,gh-dbl` | 10 |
| `qcom,gh-msgq-test` | 10 |
| `qcom,msm-mmrm` | 10 |
| `qcom,canoe-mmrm` | 10 |
| `qcom,pm7550ba-gpio` | 9 |
| `qcom,canoe-videocc` | 9 |
| `qcom,canoe-asoc-snd-stub` | 7 |
| `qcom,canoe-rcm` | 7 |
| `qcom,canoep-rcm` | 7 |
| `qcom,alor-llcc` | 7 |
| `qcom,canoe-vidc-v2` | 7 |
| `qcom,alor-mtp` | 6 |
| `usb-nop-xceiv` | 6 |
| `qcom,chora-mtp` | 6 |
| `qcom,chorap-mtp` | 6 |
| `qcom,qmp-sdca-dmic` | 6 |
| `bytedance,chg-blackbox` | 6 |
| `qcom,gdsc` | 6 |
| `qcom,gh-secure-vm-loader` | 6 |
| `arm,arch-cache` | 6 |
| `qcom,atp` | 5 |
| `qcom,alor-qrd` | 5 |
| `qcom,kiwi` | 5 |
| `slim217,221` | 5 |
| `qcom,cnss-kiwi` | 5 |
| `qcom,adreno-gpu-gen8-2-0` | 5 |
| `qcom,canoe-vidc` | 5 |
| `qcom,canoe-videocc-v2` | 5 |
| `qcom,adreno-gpu-gen8-2-1` | 5 |
| `qcom,alor-dispcc` | 5 |
| `gunyah-cma-vm-mem` | 5 |
| `qcom,msm-adspsleepmon-rpmsg` | 5 |
| `goodix,gt9916` | 4 |
| `qcom,alor-rcm` | 4 |
| `qcom,alorp-mtp` | 4 |
| `qcom,alor-cvp` | 4 |
| `qcom,chora-qrd` | 4 |
| `qcom,chorap-qrd` | 4 |
| `qcom,fsa4480-i2c` | 4 |
| `qcom,smem_mailbox` | 4 |
| `qcom,qbt-handler` | 4 |
| `qcom,alorp-qrd` | 3 |
| `qcom,rumi` | 3 |
| `qcom,usb-emu-phy` | 3 |
| `qcom,ufs-phy-qrbtc-sdm845` | 3 |
| `qcom,wsa885x-i2c` | 3 |
| `qcom,chora-cdp` | 3 |
| `qcom,chorap-cdp` | 3 |
| `qcom,chora-rcm` | 3 |
| `qcom,chorap-rcm` | 3 |
| `bd,disp-gowin-box-spi` | 3 |
| `bd,disp-gowin-hmd-spi` | 3 |
| `bd,disp-gowin-box-i2c` | 3 |
| `bd,disp-gowin-hmd-i2c` | 3 |
| `qcom,alor-tlmm` | 3 |
| `qcom,alor-clk_virt` | 3 |
| `qcom,alor-mc_virt` | 3 |
| `qcom,alor-aggre1_noc` | 3 |
| `qcom,alor-aggre2_noc` | 3 |
| `qcom,alor-cnoc_cfg` | 3 |
| `qcom,alor-cnoc_main` | 3 |
| `qcom,alor-gem_noc` | 3 |
| `qcom,alor-lpass_ag_noc` | 3 |
| `qcom,alor-lpass_lpiaon_noc` | 3 |
| `qcom,alor-lpass_lpicx_noc` | 3 |
| `qcom,alor-mmss_noc` | 3 |
| `qcom,alor-nsp_noc` | 3 |
| `qcom,alor-pcie_anoc` | 3 |
| `qcom,alor-system_noc` | 3 |
| `qcom,alor-pcie-pdc` | 3 |
| `qcom,alor-qfprom` | 3 |
| `qcom,alor-wpss-pas` | 3 |
| `qcom,alor-cambistmclkcc` | 3 |
| `qcom,alor-camcc` | 3 |
| `qcom,alor-evacc` | 3 |
| `qcom,alor-gcc` | 3 |
| `qcom,alor-gpucc` | 3 |
| `qcom,alor-videocc` | 3 |
| `qcom,alor-debugcc` | 3 |
| `qcom,alor-rpmh-clk` | 3 |
| `qcom,alor-pdc` | 3 |
| `qcom,sys-pm-alor` | 3 |
| `qcom,alor-modem-pas` | 3 |
| `qcom,alor-adsp-pas` | 3 |
| `qcom,alor-cdsp-pas` | 3 |
| `qcom,alor-soccp-pas` | 3 |
| `qcom,adreno-gpu-gen8-9-0` | 3 |
| `qcom,cache-allocation-alor` | 3 |
| `qcom,alor-vidc` | 3 |
| `qcom,msm_gsi` | 3 |
| `qcom,rmnet-ipa3` | 3 |
| `qcom,pil-tz-generic` | 3 |
| `qcom,ipa` | 3 |
| `qcom,smp2p-map-ipa-1-out` | 3 |
| `qcom,smp2p-map-ipa-1-in` | 3 |
| `qcom,ipa-smmu-ap-cb` | 3 |
| `qcom,ipa-smmu-wlan-cb` | 3 |
| `qcom,ipa-smmu-uc-cb` | 3 |
| `qcom,ipa-smmu-11ad-cb` | 3 |
| `qcom,msm-mmrm-test` | 3 |
| `qcom,canoe-mmrm-test` | 3 |
| `qcom,alor-cdp` | 2 |
| `qcom,alorp-cdp` | 2 |
| `qcom,alorp-rcm` | 2 |
| `qcom,wcn786x` | 2 |
| `qcom,canoe-atp` | 2 |
| `qcom,canoep-atp` | 2 |
| `qcom,canoep-hdk` | 2 |
| `qcom,hdk` | 2 |
| `lt,lt9611uxc` | 2 |
| `qcom,chora-atp` | 2 |
| `qcom,chorap-atp` | 2 |
| `focaltech,fts_ts` | 2 |
| `awinic,aw882xx_smartpa` | 2 |
| `qcom,msm-sps-v1_7-4k` | 2 |
| `qcom,adreno-gpu-gen8-17-0` | 2 |
| `qcom,gpu-pwrlevel-bins` | 2 |
| `qcom,chora-rpmh-clk` | 2 |
| `qcom,chora-pdc` | 2 |
| `qcom,sde-rsc-rpmh` | 2 |
| `arm,arm64-kryo-cpu-erp` | 2 |
| `qcom,core-hang-detect` | 2 |
| `qcom,spmi-pmic-arb` | 2 |
| `qcom,spmi-pmic-arb-debug` | 2 |
| `qcom,chora-tlmm` | 2 |
| `qcom,chora-qfprom` | 2 |
| `qcom,cpuss-sleep-stats` | 2 |
| `qcom,sys-pm-chora` | 2 |
| `qcom,chora-camcc` | 2 |
| `qcom,chora-dispcc` | 2 |
| `qcom,chora-gcc` | 2 |
| `qcom,chora-gpucc` | 2 |
| `qcom,chora-gx_clkctl` | 2 |
| `qcom,chora-tcsrcc` | 2 |
| `qcom,chora-videocc` | 2 |
| `qcom,chora-debugcc` | 2 |
| `qcom,cpufreq-epss` | 2 |
| `qcom,cpufreq-hw-epss-debug` | 2 |
| `qcom,cpucp` | 2 |
| `qcom,chora-adsp-pas` | 2 |
| `qcom,chora-modem-pas` | 2 |
| `qcom,chora-clk_virt` | 2 |
| `qcom,chora-mc_virt` | 2 |
| `qcom,chora-aggre1_noc` | 2 |
| `qcom,chora-cnoc_cfg` | 2 |
| `qcom,chora-cnoc_main` | 2 |
| `qcom,chora-gem_noc` | 2 |
| `qcom,chora-lpass_ag_noc` | 2 |
| `qcom,chora-mmss_noc` | 2 |
| `qcom,chora-pcie_anoc` | 2 |
| `qcom,chora-system_noc` | 2 |
| `qcom,chora-wpss-pas` | 2 |
| `qcom,usb-snps-eusb2-phy` | 2 |
| `qcom,epss` | 2 |
| `qcom,chora-vidc` | 2 |
| `qcom,dsi-ctrl-hw-v2.8` | 2 |
| `qcom,dsi-phy-v5.2` | 2 |
| `qcom,sde-rsc` | 2 |
| `qcom,whale-camcc` | 2 |
| `qcom,whale-evacc` | 2 |
| `qcom,whale-gpucc` | 2 |
| `qcom,whale-videocc` | 2 |
| `qcom,adreno-gpu-gen8-5-0` | 2 |
| `qcom,canoe-vidc-v3` | 2 |
| `qcom,alor-atp` | 1 |
| `qcom,alorp-atp` | 1 |
| `qcom,alor-rumi` | 1 |
| `qcom,canoe-rumi` | 1 |
| `qcom,chora-rumi` | 1 |
| `qcom,whale` | 1 |
| `qcom,whalep` | 1 |

</details>
