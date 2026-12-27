import React from "react";
import { fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { beforeEach, expect, it, vi } from "vitest";
import { ForgotPassword, ResetPassword } from "./PasswordReset";

const { post, resetPassword } = vi.hoisted(() => ({ post: vi.fn(), resetPassword: vi.fn() }));
vi.mock("@/lib/auth", () => ({ useAuth: () => ({ resetPassword }) }));
vi.mock("@/lib/api", () => ({ http: { post }, formatError: error => error.message }));

const open = page => render(<MemoryRouter><Routes><Route path="/" element={page} /><Route path="/today" element={<p>Today page</p>} /></Routes></MemoryRouter>);
beforeEach(() => { vi.clearAllMocks(); window.history.replaceState(null, "", "/reset-password"); });

it("asks for a link without saying whether the account exists", async () => {
  post.mockResolvedValue({ data: { ok: true } });
  open(<ForgotPassword />);
  fireEvent.change(screen.getByLabelText("Email"), { target: { value: "a@example.com" } });
  fireEvent.click(screen.getByRole("button", { name: "Send reset link" }));
  expect(await screen.findByText(/If a@example.com has a Syllo account/)).toBeInTheDocument();
  expect(post).toHaveBeenCalledWith("/auth/password/forgot", { email: "a@example.com" });
});

it("saves the new password, signs in and hides the link", async () => {
  window.history.replaceState(null, "", "/reset-password#one-time-token");
  resetPassword.mockResolvedValue({});
  open(<ResetPassword />);
  expect(window.location.hash).toBe("");
  fireEvent.change(screen.getByLabelText(/New password/), { target: { value: "brand-new-pass" } });
  fireEvent.click(screen.getByRole("button", { name: "Save and sign in" }));
  expect(await screen.findByText("Today page")).toBeInTheDocument();
  expect(resetPassword).toHaveBeenCalledWith("one-time-token", "brand-new-pass");
});

it("offers a new link when this one is used or missing", async () => {
  window.history.replaceState(null, "", "/reset-password#old");
  resetPassword.mockRejectedValue(new Error("This link has expired"));
  const view = open(<ResetPassword />);
  fireEvent.change(screen.getByLabelText(/New password/), { target: { value: "brand-new-pass" } });
  fireEvent.click(screen.getByRole("button", { name: "Save and sign in" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("This link has expired");
  view.unmount();
  open(<ResetPassword />);
  expect(screen.getByRole("link", { name: "Get a new link" })).toHaveAttribute("href", "/forgot-password");
});
