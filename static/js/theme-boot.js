/* 首屏主题设置，杜绝白屏闪烁。原为 index.html 内联脚本，因 CSP script-src 'self' 外置；
   必须保持在 <head> 中、位于 app.css 之前的阻塞位置，时序不能挪动。

   主题：ink（水墨） / manga（漫画）。
   历史值 light / dark 会在首屏映射并回写，老用户不会掉回默认。 */
(function () {
  var VALID = { ink: 1, manga: 1 };
  var LEGACY = { light: 'ink', dark: 'manga' };
  var t = null;
  try { t = localStorage.getItem('al-theme'); } catch (e) { /* 无痕模式 */ }
  if (LEGACY[t]) t = LEGACY[t];
  if (!VALID[t]) t = 'ink';
  document.documentElement.setAttribute('data-theme', t);
  try { localStorage.setItem('al-theme', t); } catch (e) { /* 忽略写入失败 */ }
})();
// 精简模式（al-slim）：在首帧渲染前就打上属性，避免导航闪现
try {
  if (localStorage.getItem('al-slim') === '1') {
    document.documentElement.setAttribute('data-slim', '1');
  }
} catch (e) { /* 无痕模式等 */ }
