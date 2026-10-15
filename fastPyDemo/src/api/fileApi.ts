export interface FileInfo {
  uri: string
  content: string
  name: string
}

export async function listFiles(): Promise<string[]> {
  const res = await fetch('/api/files')
  if (!res.ok) throw new Error(`Failed to list files: ${res.statusText}`)
  return res.json()
}

export async function readFile(path: string): Promise<FileInfo> {
  const res = await fetch(`/api/files/${path}`)
  if (!res.ok) throw new Error(`Failed to read file: ${res.statusText}`)
  return res.json()
}

export async function writeFile(path: string, content: string): Promise<void> {
  const res = await fetch(`/api/files/${path}`, {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ content }),
  })
  if (!res.ok) throw new Error(`Failed to write file: ${res.statusText}`)
}

export async function createFile(path: string, content: string): Promise<void> {
  const res = await fetch(`/api/files/${path}`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ content }),
  })
  if (!res.ok) throw new Error(`Failed to create file: ${res.statusText}`)
}

export async function deleteFile(path: string): Promise<void> {
  const res = await fetch(`/api/files/${path}`, { method: 'DELETE' })
  if (!res.ok) throw new Error(`Failed to delete file: ${res.statusText}`)
}
