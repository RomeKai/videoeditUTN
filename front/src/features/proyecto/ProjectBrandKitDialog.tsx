'use client';

import { useState, type FormEvent } from 'react';
import type { Project } from '@/api/contracts/projects';
import { useBrandKits, useSetProjectBrandKit } from '@/api/hooks';
import { BRAND_KIT_FREE, BRAND_KIT_APPLIES } from '@/lib/brand-kit';
import { errorMessage } from '@/lib/error-messages';
import { Button, Dialog, Field, Select, useToast } from '@/ui';

export interface ProjectBrandKitDialogProps {
  project: Pick<Project, 'id' | 'brand_kit' | 'brand_kit_name'>;
  onClose: () => void;
}

/**
 * D1 and D5 › Brand kit › Cambiar: saves the project's kit with its PATCH. Free: no render reads the kit yet,
 * so it never renders again nor goes through the cost dialog. Mounted only while open.
 */
export function ProjectBrandKitDialog({ project, onClose }: ProjectBrandKitDialogProps) {
  const kits = useBrandKits();
  const save = useSetProjectBrandKit(project.id);
  const toast = useToast();
  const [choice, setChoice] = useState(project.brand_kit ?? '');
  const list = kits.data ?? [];
  const options = list.map((kit) => ({ value: kit.id, label: kit.is_default ? `${kit.name} (por defecto)` : kit.name }));
  // The current kit stays selectable while the list loads (or if the list does not bring it).
  if (project.brand_kit && !list.some((kit) => kit.id === project.brand_kit)) {
    options.unshift({ value: project.brand_kit, label: project.brand_kit_name ?? 'Brand kit actual' });
  }

  const submit = (event: FormEvent) => {
    event.preventDefault();
    const next = choice || null;
    if (next === project.brand_kit) {
      onClose();
      return;
    }
    save.mutate(next, {
      onSuccess: () => {
        toast.success(next ? 'Brand kit guardado. No se cobró nada: los clips lo toman cuando los volvés a renderizar.' : 'El proyecto quedó sin brand kit. Los clips lo pierden cuando los volvés a renderizar.');
        onClose();
      },
    });
  };

  return (
    <Dialog
      open
      onClose={onClose}
      size="sm"
      title="Cambiar el brand kit"
      description={BRAND_KIT_FREE}
      footer={
        <>
          <Button variant="ghost" onClick={onClose}>
            Cancelar
          </Button>
          <Button variant="primary" type="submit" form="project-brand-kit" loading={save.isPending}>
            Guardar
          </Button>
        </>
      }
    >
      <form id="project-brand-kit" onSubmit={submit} noValidate>
        <Field label="Brand kit" hint={BRAND_KIT_APPLIES} error={save.isError ? errorMessage(save.error, 'No pudimos guardar el brand kit.') : undefined}>
          <Select value={choice} onChange={(event) => setChoice(event.target.value)} options={[...options, { value: '', label: 'Sin brand kit' }]} data-autofocus />
        </Field>
      </form>
    </Dialog>
  );
}
