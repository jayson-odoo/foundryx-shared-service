import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import type { WorkflowFiles } from './builder-adapter';
import { SendFileField } from './send-file-field';

const PDF = new File(['%PDF'], 'price-list.pdf', { type: 'application/pdf' });

function setup(props: Partial<Parameters<typeof SendFileField>[0]> = {}) {
  const onChange = vi.fn();
  const onError = vi.fn();
  const files: WorkflowFiles = {
    upload: vi.fn().mockResolvedValue({
      fileId: 'wff_1', name: 'price-list.pdf', mimeType: 'application/pdf', sizeBytes: 4, kind: 'DOCUMENT',
    }),
  };
  render(
    <SendFileField
      files={files}
      value=""
      fileName=""
      fileKind=""
      channelType={undefined}
      groups={[]}
      disabled={false}
      onChange={onChange}
      onError={onError}
      {...props}
    />,
  );
  return { onChange, onError, files };
}

const choose = (file: File) =>
  fireEvent.change(screen.getByTestId('send-file-input'), { target: { files: [file] } });

describe('SendFileField', () => {
  it('stores the uploaded file as its id with its name and kind', async () => {
    const { onChange } = setup();
    choose(PDF);
    await waitFor(() =>
      expect(onChange).toHaveBeenCalledWith({ file: 'wff_1', fileName: 'price-list.pdf', fileKind: 'DOCUMENT' }),
    );
  });

  it('reports the server reason when the upload is refused', async () => {
    const files: WorkflowFiles = {
      upload: vi.fn().mockRejectedValue({ body: { error: { message: 'This file type cannot be sent.' } } }),
    };
    const { onError, onChange } = setup({ files });
    choose(PDF);
    await waitFor(() => expect(onError).toHaveBeenCalledWith('This file type cannot be sent.'));
    expect(onChange).not.toHaveBeenCalled();
  });

  it('does not upload a file over the limit', () => {
    const big = new File(['x'], 'big.pdf');
    Object.defineProperty(big, 'size', { value: 17 * 1024 * 1024 });
    const { files, onError } = setup();
    choose(big);
    expect(files.upload).not.toHaveBeenCalled();
    expect(onError).toHaveBeenCalled();
  });

  it('offers only the link when the host cannot store files', () => {
    setup({ files: undefined });
    expect(screen.queryByText('Upload file')).toBeNull();
    expect(screen.getByLabelText('File link')).toBeInTheDocument();
  });

  it('shows a stored file, which can be removed', () => {
    const { onChange } = setup({ value: 'wff_1', fileName: 'price-list.pdf', fileKind: 'DOCUMENT' });
    expect(screen.getByText('price-list.pdf')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Remove file' }));
    expect(onChange).toHaveBeenCalledWith({ file: '', fileName: '', fileKind: '' });
  });

  it('refuses a document on a channel that does not carry one', () => {
    setup({ value: 'wff_1', fileKind: 'DOCUMENT', channelType: 'INSTAGRAM' });
    expect(screen.getByText(/does not support file attachments/)).toBeInTheDocument();
  });
});
