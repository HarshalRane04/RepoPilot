import { cookies, headers } from "next/headers";
import type { Bootstrap, Workspace } from "../lib/api";
import { ApiError, errorMessage, publicApiBaseUrl, request, workspacePath } from "../lib/http";
import { OperatorConsole } from "./operator-console";

async function bootstrap(): Promise<Bootstrap> {
  const session = (await cookies()).get("repopilot_session")?.value;
  try {
    const data = await request<Workspace>(workspacePath, {
      session,
      base: process.env.INTERNAL_API_URL?.replace(/\/$/, "") || publicApiBaseUrl(),
      timeout: 4500,
    });
    if (data.user.mode === "local-dev-header-auth") {
      const host = (await headers()).get("host") ?? "";
      if (!/^(localhost|127\.0\.0\.1|\[::1\])(:\d+)?$/i.test(host)) {
        return { data: null, status: 0, message: "Open the local workspace on localhost." };
      }
    }
    return { data, status: 200 };
  } catch (err) {
    return { data: null, status: err instanceof ApiError ? err.status : 0, message: errorMessage(err) };
  }
}

export default async function Home() {
  return <OperatorConsole initial={await bootstrap()} />;
}
