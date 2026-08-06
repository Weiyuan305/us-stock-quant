import { createContext, type ReactNode, useContext } from "react";
import { ApiClient, apiClient } from "../api/client";

const ApiContext = createContext<ApiClient>(apiClient);

export function ApiProvider({ client = apiClient, children }: { client?: ApiClient; children: ReactNode }) {
  return <ApiContext.Provider value={client}>{children}</ApiContext.Provider>;
}

export function useApi(): ApiClient {
  return useContext(ApiContext);
}

