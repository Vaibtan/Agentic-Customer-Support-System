import { render, screen } from "@testing-library/react";
import React from "react";
import { describe, expect, it, vi } from "vitest";

import HomePage from "./page";

vi.mock("next/link", () => ({
  default: ({ href, children, ...rest }: { href: string; children: React.ReactNode }) => (
    <a href={href} {...rest}>
      {children}
    </a>
  )
}));

describe("HomePage", () => {
  it("renders chat and dashboard navigation links", () => {
    render(<HomePage />);

    expect(screen.getByRole("heading", { name: "Agentic Customer Support" })).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Open Chat" })).toHaveAttribute("href", "/chat");
    expect(screen.getByRole("link", { name: "Open Dashboard" })).toHaveAttribute("href", "/dashboard");
  });
});
