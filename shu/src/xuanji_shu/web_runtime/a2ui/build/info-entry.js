// 构建期信息提取入口：node 直接运行输出 JSON（无 DOM 依赖的模块面）。
// build 脚本用它把 catalog 组件集/协议版本写进 provenance.json，
// 作为"模型侧 catalog ↔ 渲染端 catalog"单一事实源的指纹。
import { basicCatalog } from '@a2ui/web_core/catalogs/basic/v1';

const components = basicCatalog.components instanceof Map
  ? [...basicCatalog.components.keys()]
  : Object.keys(basicCatalog.components ?? {});
const payload = {
  protocol_version: basicCatalog.protocolVersion ?? null,
  catalog_id: basicCatalog.id ?? basicCatalog.catalogId ?? null,
  components: components.sort(),
};
console.log(JSON.stringify(payload));
