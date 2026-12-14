import request from '@/api/request'

export { buildSmartListScope } from './smartListScope'

const endpoint = '/v1/ui-state/smart-lists'

export async function loadSmartLists() {
  return (await request.get(endpoint)).data
}

export async function saveSmartList(item) {
  return (await request.put(endpoint, item)).data
}

export async function deleteSmartList({ id, revision }) {
  return (await request.delete(endpoint, { data: { id, revision } })).data
}
