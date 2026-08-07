export function ScreenshotImportPlaceholder() {
  return (
    <div className="screenshot-import-placeholder">
      <div className="screenshot-placeholder-icon" aria-hidden="true">▧</div>
      <div>
        <strong>截图识别将在确定本机 OCR 方案后接入</strong>
        <p>图片不会上传，也不会在本轮被读取或保存。未来识别结果仍会先进入下方确认表。</p>
      </div>
      <button type="button" disabled>选择持仓截图（即将支持）</button>
    </div>
  );
}
