import { Slot } from "@radix-ui/react-slot";
import { cva, type VariantProps } from "class-variance-authority";
import type * as React from "react";
import { cn } from "@/lib/cn";

const buttonVariants = cva(
  "inline-flex items-center justify-center gap-1.5 whitespace-nowrap rounded-full text-[13px] font-semibold transition-all duration-150 cursor-pointer disabled:pointer-events-none disabled:opacity-50 select-none",
  {
    variants: {
      variant: {
        primary:
          "bg-accent text-white shadow-[0_6px_18px_rgba(166,61,43,0.22)] hover:bg-accent-strong hover:-translate-y-[1px]",
        secondary:
          "border border-line bg-paper-raised/90 text-ink hover:border-accent/40 hover:bg-paper-raised hover:text-accent",
        quiet:
          "bg-transparent text-ink-soft hover:bg-paper-deep/70 hover:text-ink",
        danger:
          "bg-transparent text-danger hover:bg-accent-wash",
        icon:
          "rounded-full border border-line bg-paper-raised text-ink-soft hover:border-accent/40 hover:text-ink",
      },
      size: {
        default: "h-9 px-3.5",
        sm: "h-8 px-3 text-xs",
        xs: "h-7 px-2.5 text-xs",
        icon: "h-9 w-9 p-0",
      },
    },
    defaultVariants: {
      variant: "secondary",
      size: "default",
    },
  },
);

export interface ButtonProps
  extends React.ButtonHTMLAttributes<HTMLButtonElement>,
    VariantProps<typeof buttonVariants> {
  asChild?: boolean;
}

export function Button({
  className,
  variant,
  size,
  asChild = false,
  type = "button",
  ...props
}: ButtonProps) {
  const Comp = asChild ? Slot : "button";
  return (
    <Comp
      type={asChild ? undefined : type}
      className={cn(buttonVariants({ variant, size, className }))}
      {...props}
    />
  );
}
