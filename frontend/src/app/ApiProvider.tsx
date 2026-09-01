import {
  createContext,
  type ReactNode,
  useContext,
  useEffect,
  useState,
} from "react";
import { ApiClient, apiClient } from "../api/client";
import { createRuntimeApiClient } from "../desktop/runtime";

const ApiContext = createContext<ApiClient>(apiClient);

export function ApiProvider({ client = apiClient, children }: { client?: ApiClient; children: ReactNode }) {
  return <ApiContext.Provider value={client}>{children}</ApiContext.Provider>;
}

export function useApi(): ApiClient {
  return useContext(ApiContext);
}

export function RuntimeApiProvider({
  children,
  createClient = createRuntimeApiClient,
}: {
  children: ReactNode;
  createClient?: () => Promise<ApiClient>;
}) {
  const [attempt, setAttempt] = useState(0);
  const [state, setState] = useState<
    { kind: "starting" } | { kind: "failed" } | { kind: "ready"; client: ApiClient }
  >({ kind: "starting" });

  useEffect(() => {
    let active = true;
    setState({ kind: "starting" });
    createClient().then(
      (client) => {
        if (active) setState({ kind: "ready", client });
      },
      () => {
        if (active) setState({ kind: "failed" });
      },
    );
    return () => {
      active = false;
    };
  }, [attempt, createClient]);

  if (state.kind === "starting") {
    return <div role="status" className="runtime-startup">正在启动本机核心…</div>;
  }
  if (state.kind === "failed") {
    return (
      <div role="alert" className="runtime-startup">
        <p>本机核心暂未就绪，数据与研究功能尚未启动。</p>
        <button type="button" onClick={() => setAttempt((value) => value + 1)}>重新启动</button>
      </div>
    );
  }
  return <ApiProvider client={state.client}>{children}</ApiProvider>;
}
