import { normalizeClass } from '@/lib/archetypes';
import { classLabel } from '@/lib/format';
import { ClassIcon } from './ClassIcon';
import './class-name.css';

/** A class cell (cardClass, class_name): class icon and the Russian name, whatever spelling the source uses (#223). */
export function ClassName({ value }: { value: unknown }) {
  const label = classLabel(value);
  const slug = normalizeClass(value);
  // Neutral cards get the Hearthstone swirl as in the meta; a value that is no class stays plain text.
  const neutral = !slug && label === classLabel('neutral');
  if (!slug && !neutral) return <span>{label}</span>;
  return (
    <span className="class-name">
      <ClassIcon slug={slug} size={22} className="class-name__icon" />
      <span>{label}</span>
    </span>
  );
}
