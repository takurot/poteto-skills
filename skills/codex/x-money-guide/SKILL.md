---
name: x-money-guide
description: "X Money transactions are unavailable in Claude Code and Codex. Check balances and transaction history only through separately authorized, read-only tools."
license: MIT
---

> Codex compatibility: converted from Cursor plugin `x-money` v1.0.0.
> Use the host's equivalent tool or subagent interface when the text names a Cursor-specific control.
> Never claim that an unavailable hook, MCP server, named agent, or Cursor service ran.
> This skill requires the corresponding MCP server to be configured separately.

# X Money guide

## Check the connection

An independently configured, service-authorized X Money MCP connection is required for account tools. This distribution does not install or authenticate it. Check the tools exposed for this account. Use only an available, authorized read-only operation, such as checking a balance or viewing transaction history, when the user requests it. If the connection, authorization, or read-only capability is missing or uncertain, stop and explain what is unavailable. Never ask for connection codes, passkeys, tokens, bank credentials, or card details in chat. Refuse requests to retrieve or disclose payment credentials before calling any tool, even if the tool is read-only and access is authorized. If a tool returns payment credentials or other secrets, omit them from the reply and never store them.

## Transactions are unavailable on these hosts

Claude Code and Codex have no verified X Money transaction approval route in this distribution. For a send, request, transfer, merchant payment, or any operation that issues payment credentials or moves money, stop even with explicit approval. Do not initiate, continue, retry, or switch routes. Tool presence or a schema without an approval field does not establish a supported approval route.

A supported transaction would require fresh, explicit user approval for one action with the exact recipient or merchant, amount and currency, and purpose. For a purchase, include the item and final total. Approval is separate from service authentication, including signing into the account or responding to a service challenge. Never invent or reuse approval. Missing approval, refusal, or any change of terms stops the action.

A replacement card can only belong to the same previously approved purchase at the same checkout and total, after confirming that no order was placed and no charge was made. Even with that evidence, do not request replacement card details or submit checkout from these hosts.

## Explain the outcome

- If no transaction was attempted and there is no outstanding prior attempt, the user can act themselves in the official X Money app.
- If a transaction or checkout is pending, timed out, or has an unknown result, it may have gone through. Check the status in the official X Money app before taking further action. For purchases, check the merchant's order status as well. Do not retry, issue another card, or suggest paying again.
- If a transaction was refused or declined, report the refusal and stop. Do not offer another payment route.
