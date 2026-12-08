// A2UI 官方渲染器 bundle 入口（P0）。
// @a2ui/web_core（消息处理/表达式求值/状态）+ @a2ui/lit（web components
// 渲染器）+ 官方 basic catalog v1（18 组件 + 函数）打包成单 ESM 文件，
// 在 PageView sandbox iframe 内执行。
// P1 将在 page-data 通道上接入 processMessages；P2 通过 actionHandler 上行。
import { MessageProcessor } from '@a2ui/web_core';
import { A2uiSurface } from '@a2ui/lit';
import { basicCatalog, injectBasicCatalogStyles } from '@a2ui/web_core/catalogs/basic/v1';

if (!customElements.get('a2ui-surface')) {
  throw new Error('a2ui-surface not registered');
}

/**
 * 创建渲染宿主：一个 MessageProcessor + 一个全屏 a2ui-surface。
 * 注入官方 basic catalog 默认样式（light/dark 色彩变体由 catalog 计算）。
 * onAction / onOutbound：P2 页→枢 action 上行出口（透传给壳中继）。
 */
export function createHost({ onAction, onOutbound, surfaceId = 'main' } = {}) {
  injectBasicCatalogStyles();
  const processor = new MessageProcessor([basicCatalog], onAction, {
    outboundListener: onOutbound,
  });
  const el = document.createElement('a2ui-surface');
  el.setAttribute('title', 'a2ui-official-renderer');
  document.body.appendChild(el);

  function bindMainSurface() {
    const surfaces = processor.model && processor.model.surfaces;
    let main = null;
    if (surfaces) {
      main = typeof surfaces.get === 'function' ? surfaces.get(surfaceId) : surfaces[surfaceId];
    }
    if (main) el.surface = main;
  }

  return {
    processMessages(messages) {
      processor.processMessages(messages);
      bindMainSurface();
    },
    processMessagesWithErrors(messages) {
      const errors = processor.processMessagesWithErrors(messages);
      bindMainSurface();
      return errors;
    },
    dispose() {
      el.remove();
      processor.dispose?.();
    },
  };
}

export { MessageProcessor, A2uiSurface, basicCatalog };

// 升级门禁所需的结构化版本信息（build 脚本经 info bundle 提取写 provenance）。
export const SDK_VERSIONS = { web_core: '0.17.0', lit: '0.17.0' };
export const PROTOCOL_VERSION_MIN = '1.0';
export const BASIC_COMPONENT_NAMES = Object.keys(basicCatalog.components);
