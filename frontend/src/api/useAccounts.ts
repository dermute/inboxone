import { mailKeys } from "./mailKeys";
import { projectAccounts } from "../store/mailProjection";
import { useMemo } from "react";
import { cancelMailboxQueue, useMailQueue } from "../store/mailQueue";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { api } from "./client";
import { mailboxReplaced } from "./mailboxReplacement";
import type { Account, AccountCreateBasic, Folder, TestConnectionResult } from "./types";

export function useAccounts() {
  return useQuery({
    queryKey: mailKeys.accounts,
    queryFn: () => api.get<Account[]>("/api/accounts"),
  });
}

export function useProjectedAccounts() {
  const { data } = useAccounts();
  const queue = useMailQueue();
  return useMemo(() => data && projectAccounts(data, queue), [data, queue]);
}

export function useCreateAccount() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (payload: AccountCreateBasic) => api.post<Account>("/api/accounts", payload),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: mailKeys.accounts }),
  });
}

export function useUpdateAccount() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: ({ id, payload }: {
      id: number;
      payload: Partial<AccountCreateBasic> & { is_active?: boolean; replace_mailbox_revision?: number };
    }) => api.put<Account>(`/api/accounts/${id}`, payload),
    onMutate: ({ id, payload }) => {
      if (payload.replace_mailbox_revision !== undefined) cancelMailboxQueue(id);
    },
    onSuccess: (account, { payload }) => {
      if (payload.replace_mailbox_revision !== undefined &&
        account.mailbox_revision !== payload.replace_mailbox_revision) {
        mailboxReplaced(queryClient, account.id, account.mailbox_revision);
      }
      return queryClient.invalidateQueries({ queryKey: mailKeys.accounts });
    },
  });
}

export function useDeleteAccount() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (id: number) => api.delete(`/api/accounts/${id}`),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: mailKeys.accounts }),
  });
}

export function useTestConnection() {
  return useMutation({
    mutationFn: (id: number) => api.post<TestConnectionResult>(`/api/accounts/${id}/test-connection`),
  });
}

export function useAccountFolders(accountId: number | null) {
  return useQuery({
    queryKey: mailKeys.accountFolders(accountId),
    queryFn: () => api.get<Folder[]>(`/api/accounts/${accountId}/folders`),
    enabled: accountId !== null,
  });
}

export function useUpdateAccountFolders(accountId: number) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (folders: { imap_path: string; is_inbox: boolean }[]) =>
      api.put<Folder[]>(`/api/accounts/${accountId}/folders`, { folders }),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: mailKeys.accounts });
      queryClient.invalidateQueries({ queryKey: mailKeys.accountFolders(accountId) });
      queryClient.invalidateQueries({ queryKey: mailKeys.messages });
    },
  });
}
