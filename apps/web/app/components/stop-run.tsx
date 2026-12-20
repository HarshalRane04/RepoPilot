import { useState } from "react";
import { Square } from "lucide-react";
import { Button, Dialog } from "./ui";

export function StopRun({ pending, onStop }: { pending: boolean; onStop: () => void }) {
  const [confirm, setConfirm] = useState(false);
  return <>
    <Button icon={Square} onClick={() => setConfirm(true)} disabled={pending}>Stop</Button>
    {confirm && <Dialog title="Stop this run?" close={() => setConfirm(false)}>
      <p>A command already in progress may still finish. RepoPilot will stop scheduling further steps.</p>
      <div className="actions end"><Button onClick={() => setConfirm(false)}>Keep running</Button>
        <Button variant="danger" loading={pending} onClick={() => {
          setConfirm(false);
          onStop();
        }}>Stop run</Button></div>
    </Dialog>}
  </>;
}
