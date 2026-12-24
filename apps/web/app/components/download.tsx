import { Download } from "lucide-react";
import { problem, publicApiBaseUrl } from "../../lib/http";
import { useAction, useWorkspace } from "../data";
import { Button } from "./ui";

export function DownloadFile({ path, filename, label, primary }: { path: string; filename: string; label: string; primary?: boolean }) {
  const { notify } = useWorkspace();
  const action = useAction();
  function download() {
    void action.run(async () => {
      try {
        const response = await fetch(publicApiBaseUrl() + path, { credentials: "include", cache: "no-store", signal: AbortSignal.timeout(30000) });
        if (!response.ok) throw new Error(problem(await response.json().catch(() => null), response.status));
        const blob = await response.blob();
        const url = URL.createObjectURL(blob);
        const anchor = document.createElement("a");
        anchor.href = url;
        anchor.download = filename;
        anchor.click();
        setTimeout(() => URL.revokeObjectURL(url), 30000);
      } catch (err) {
        notify(err instanceof Error ? err.message : "File unavailable.", "danger");
      }
    });
  }
  return <Button icon={Download} loading={action.pending} onClick={download} variant={primary ? "primary" : "default"}>{label}</Button>;
}
