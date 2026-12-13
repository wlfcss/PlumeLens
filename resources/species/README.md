# 物种名录与百科资料

## 当前数据来源

- DINOv3 species v4 按 [分类表](../../engine/models/species/canonical_extended.parquet) 的 `class_id` 对应模型输出。当前共 1591 类，其中 1514 类的 `scope` 为 `v12`，77 类为 `extra`。更换分类表时须核对[模型权重与清单](../../engine/models/README.md)。
- [前端](../../renderer/src/lib/species-wiki.ts) 启动时加载[名称与别名](../../renderer/src/lib/species-catalog.json)，查看详情时按需加载[百科正文](../../renderer/src/lib/species-wiki-bodies.json)。两份数据通过 `canonical_sci` 关联。
- 离线封面按[封面清单](../species-artwork/manifest.json) 分发，来源与授权见[第三方归因](../species-artwork/THIRD_PARTY_ATTRIBUTIONS.md)。

## 更新图鉴

[百科缓存](../../engine/models/species_wiki.parquet) 供构建脚本读取，可能包含历史物种。仅在需要联网补充资料时运行 [fetch_species_wiki.py](../../scripts/fetch_species_wiki.py)。分类表或缓存变更后，在仓库根目录[重新生成前端数据](../../scripts/build_species_wiki_json.py)。

```bash
uv run python scripts/build_species_wiki_json.py
```

核对两份 JSON 与分类表的学名集合。[封面下载脚本](../../scripts/download_species_artwork.py) 从缓存枚举有效图片地址，重建封面时还要核对清单、图片文件和归因，避免引入分类表之外的旧条目。

## 本目录的参考资料

| 文件                                                      | 用途                                 |
| --------------------------------------------------------- | ------------------------------------ |
| [中国鸟类名录 v12.0](中国观鸟年报-中国鸟类名录_v12.0.xls) | 国内名录的上游参考                   |
| [中国鸟类名称对照表](中国鸟类名称对照表.xlsx)             | 核对中文名、别名和拉丁名             |
| [species_list_1301.csv](species_list_1301.csv)            | 仅用于追溯旧版 species v3 的识别范围 |
