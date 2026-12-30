import { useState } from "react";
import { IconEye, IconEyeOff } from "./Icons";

interface PasswordInputProps {
  name?: string;
  placeholder?: string;
  required?: boolean;
  minLength?: number;
  autoComplete?: string;
  value?: string;
  onChange?: (val: string) => void;
}

export function PasswordInput({
  name,
  placeholder = "Enter password",
  required,
  minLength,
  autoComplete,
  value,
  onChange,
}: PasswordInputProps) {
  const [visible, setVisible] = useState(false);

  return (
    <div className="password-field-wrap">
      <input
        name={name}
        type={visible ? "text" : "password"}
        placeholder={placeholder}
        required={required}
        minLength={minLength}
        autoComplete={autoComplete}
        value={value}
        onChange={onChange ? (e) => onChange(e.target.value) : undefined}
      />
      <button
        type="button"
        className="password-toggle-btn"
        onClick={() => setVisible((v) => !v)}
        aria-label={visible ? "Hide password" : "Show password"}
        title={visible ? "Hide password" : "Show password"}
      >
        {visible ? <IconEyeOff size={18} /> : <IconEye size={18} />}
        <span>{visible ? "Hide" : "Show"}</span>
      </button>
    </div>
  );
}
