import { ThemeContext } from '@rspress/core/runtime';
import { Moon, Sun } from 'lucide-react';
import { useContext } from 'react';
import './index.css';

export * from '@rspress/core/theme-original';
export { HomeLayout } from './HomeLayout';

export function SwitchAppearance({ onClick }: { onClick?: () => void }) {
  const { theme, setTheme } = useContext(ThemeContext);
  const dark = theme === 'dark';
  const Icon = dark ? Moon : Sun;

  return (
    <button
      className="gf-theme-toggle"
      type="button"
      aria-label="深色模式"
      aria-pressed={dark}
      onClick={() => {
        setTheme?.(dark ? 'light' : 'dark');
        onClick?.();
      }}
    >
      <Icon size={20} aria-hidden="true" />
    </button>
  );
}
