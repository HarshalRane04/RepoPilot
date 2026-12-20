import { createContext, useContext } from "react";
import type { Review, TaskDetail, Timeline } from "../../lib/api";
import type { TaskTab } from "../lib/workspace";

export type Desk = TaskDetail & {
  tab: TaskTab;
  link: (tab: TaskTab) => string;
  historical: boolean;
  writable: boolean;
  runId: string | null;
  review?: Review;
  events?: Timeline;
  pending: boolean;
  act: (job: () => Promise<unknown>, options?: { message?: string; to?: TaskTab; latest?: boolean }) => Promise<void>;
  reload: () => Promise<void>;
};
export const DeskContext = createContext<Desk | null>(null);
export function useDesk() {
  const value = useContext(DeskContext);
  if (!value) throw new Error("Missing task context");
  return value;
}
