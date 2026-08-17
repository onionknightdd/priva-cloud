export function getUserDisplayName(user) {
  const displayName = typeof user?.display_name === 'string' ? user.display_name.trim() : ''
  return displayName || user?.username || ''
}
