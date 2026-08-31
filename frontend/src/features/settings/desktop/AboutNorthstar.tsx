import { useEffect, useState } from "react";
import {
  getBuildInfo,
  openReleasePage,
  type NorthstarBuildInfo,
} from "../../../desktop/buildInfo";

export interface NorthstarBuildInfoClient {
  getBuildInfo(): Promise<NorthstarBuildInfo>;
  openReleasePage(url: string): Promise<void>;
}

const defaultClient: NorthstarBuildInfoClient = { getBuildInfo, openReleasePage };

export function AboutNorthstar({
  desktop = defaultClient,
}: {
  desktop?: NorthstarBuildInfoClient;
}) {
  const [info, setInfo] = useState<NorthstarBuildInfo | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let current = true;
    desktop.getBuildInfo().then(
      (value) => current && setInfo(value),
      () => current && setError("无法读取此安装包的版本信息。"),
    );
    return () => {
      current = false;
    };
  }, [desktop]);

  return (
    <section aria-labelledby="about-northstar-title">
      <header className="settings-section-heading">
        <div>
          <p className="eyebrow">ABOUT</p>
          <h2 id="about-northstar-title">关于 Northstar</h2>
        </div>
        <p>版本信息来自当前安装包，检查更新只打开受控版本页，不会静默下载或安装。</p>
      </header>
      {error && <p role="alert" className="settings-error">{error}</p>}
      {info && (
        <div className="desktop-setting-card about-northstar-card">
          <dl>
            <div><dt>版本</dt><dd>{info.version}</dd></div>
            <div><dt>架构</dt><dd>{info.target}</dd></div>
            <div><dt>提交</dt><dd title={info.commit}>{info.commit.slice(0, 12)}</dd></div>
            <div><dt>构建时间</dt><dd>{info.built_at}</dd></div>
          </dl>
          <div className="provider-actions">
            <button
              type="button"
              onClick={() => void desktop.openReleasePage(info.release_page_url)}
            >
              打开私有版本页
            </button>
          </div>
        </div>
      )}
    </section>
  );
}
