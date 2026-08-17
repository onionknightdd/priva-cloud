import { useState, useEffect, useCallback, useRef, useMemo } from 'react'
import { useTranslation } from 'react-i18next'
import { Bot, Check, AlertCircle, Eye, EyeOff, ChevronRight, ChevronLeft, ChevronDown, Search } from 'lucide-react'
import useOverlayTransition from '@shared/motion/useOverlayTransition'
import usePopoverTransition from '@shared/motion/usePopoverTransition'
import StepSlide from '@shared/motion/StepSlide'
import LanguageToggleButton from '@shared/components/shared/LanguageToggleButton'
import useSettingsStore from '../../stores/settingsStore'
import safeStorage from '@shared/utils/safeStorage'

function FilterableModelSelect({ models, value, onChange, label, labelStyle, inputStyle }) {
  const { t } = useTranslation()
  const [open, setOpen] = useState(false)
  const [filter, setFilter] = useState('')
  const containerRef = useRef(null)
  const filterRef = useRef(null)
  // Canonical popover envelope (M7): opacity + 4px drop, 200ms both ways.
  const { mounted: menuMounted, popRef } = usePopoverTransition({ open })

  const filtered = useMemo(() => {
    if (!filter.trim()) return models
    const q = filter.toLowerCase()
    return models.filter((m) => m.id.toLowerCase().includes(q))
  }, [models, filter])

  useEffect(() => {
    const handler = (e) => {
      if (containerRef.current && !containerRef.current.contains(e.target)) {
        setOpen(false)
        setFilter('')
      }
    }
    if (open) document.addEventListener('mousedown', handler)
    return () => document.removeEventListener('mousedown', handler)
  }, [open])

  useEffect(() => {
    if (open && filterRef.current) filterRef.current.focus()
  }, [open])

  return (
    <div>
      <label style={labelStyle}>{label}</label>
      <div className="relative" ref={containerRef}>
        <div className="flex items-center" style={{ position: 'relative' }}>
          <input
            type="text"
            readOnly
            value={value || ''}
            placeholder={t('setupWizard.selectModel')}
            style={{
              ...inputStyle,
              fontFamily: 'var(--font-code)',
              fontSize: 12,
              paddingRight: 28,
              cursor: 'text',
            }}
            onClick={() => setOpen(!open)}
          />
          <button
            type="button"
            style={{
              position: 'absolute',
              right: 0,
              top: 0,
              bottom: 0,
              width: 28,
              background: 'transparent',
              border: 'none',
              cursor: 'pointer',
              display: 'flex',
              alignItems: 'center',
              justifyContent: 'center',
              color: 'var(--text-dim)',
            }}
            onClick={() => setOpen(!open)}
            tabIndex={-1}
          >
            <ChevronDown size={12} strokeWidth={1.5} />
          </button>
        </div>

        {menuMounted && (
          <div
            ref={popRef}
            className="absolute left-0 right-0 flex flex-col"
            style={{
              top: '100%',
              marginTop: 2,
              background: 'var(--bg-elevated)',
              border: '1px solid var(--border)',
              borderRadius: 4,
              maxHeight: 200,
              zIndex: 60,
              pointerEvents: open ? 'auto' : 'none',
            }}
          >
            <div
              className="flex items-center gap-2 px-2 flex-shrink-0"
              style={{ borderBottom: '1px solid var(--border)' }}
            >
              <Search size={12} strokeWidth={1.5} style={{ color: 'var(--text-dim)', flexShrink: 0 }} />
              <input
                ref={filterRef}
                type="text"
                value={filter}
                onChange={(e) => setFilter(e.target.value)}
                placeholder={t('setupWizard.filterModels')}
                className="flex-1 py-2 text-xs"
                style={{
                  background: 'transparent',
                  border: 'none',
                  outline: 'none',
                  color: 'var(--text-primary)',
                  fontFamily: 'var(--font-code)',
                  fontSize: 12,
                  minWidth: 0,
                }}
              />
            </div>
            <div className="overflow-y-auto" style={{ maxHeight: 160 }}>
              {filtered.length === 0 ? (
                <div className="px-3 py-2 text-xs" style={{ color: 'var(--text-dim)' }}>
                  {t('setupWizard.noMatches')}
                </div>
              ) : (
                filtered.map((m) => {
                  const isActive = value === m.id
                  return (
                    <button
                      key={m.id}
                      type="button"
                      className="flex items-center w-full px-3 py-2 text-xs"
                      style={{
                        background: isActive ? 'var(--bg-surface)' : 'transparent',
                        border: 'none',
                        borderLeft: isActive ? '2px solid var(--cyan)' : '2px solid transparent',
                        color: isActive ? 'var(--text-primary)' : 'var(--text-secondary)',
                        cursor: 'pointer',
                        fontFamily: 'var(--font-code)',
                        fontSize: 12,
                        textAlign: 'left',
                        transition: 'background 150ms ease',
                        wordBreak: 'break-all',
                      }}
                      onClick={() => {
                        onChange(m.id)
                        setOpen(false)
                        setFilter('')
                      }}
                      onMouseEnter={(e) => {
                        if (!isActive) e.currentTarget.style.background = 'var(--bg-surface)'
                      }}
                      onMouseLeave={(e) => {
                        if (!isActive) e.currentTarget.style.background = 'transparent'
                      }}
                    >
                      {m.id}
                    </button>
                  )
                })
              )}
            </div>
          </div>
        )}
      </div>
    </div>
  )
}

function SetupWizardBody({ onComplete, onDismissed, active, panelRef, backdropRef }) {
  const { t } = useTranslation()
  const [step, setStep] = useState(1)
  const [baseUrl, setBaseUrl] = useState('')
  const [authToken, setAuthToken] = useState('')
  const [showToken, setShowToken] = useState(false)
  const [connectionStatus, setConnectionStatus] = useState(null) // null | 'loading' | 'success' | 'error'
  const [connectionError, setConnectionError] = useState('')
  const [connectionErrorKey, setConnectionErrorKey] = useState(null)
  const [defaultModel, setDefaultModel] = useState('')
  const [opusModel, setOpusModel] = useState('')
  const [sonnetModel, setSonnetModel] = useState('')
  const [haikuModel, setHaikuModel] = useState('')
  const [visionModel, setVisionModel] = useState('')
  const [saving, setSaving] = useState(false)

  const models = useSettingsStore((s) => s.models)
  const saveDefaultProfile = useSettingsStore((s) => s.saveDefaultProfile)
  const saveVisionModel = useSettingsStore((s) => s.saveVisionModel)
  const fetchModels = useSettingsStore((s) => s.fetchModels)

  // Auto-fetch models when both fields are filled
  const tryFetchModels = useCallback(async () => {
    if (!baseUrl.trim() || !authToken.trim()) return
    setConnectionStatus('loading')
    setConnectionError('')
    setConnectionErrorKey(null)

    // Save credentials first so the backend can use them
    try {
      await saveDefaultProfile({
        ANTHROPIC_BASE_URL: baseUrl.trim(),
        ANTHROPIC_AUTH_TOKEN: authToken.trim(),
      })
    } catch (err) {
      setConnectionStatus('error')
      setConnectionErrorKey('setupWizard.credentialsSaveFailed')
      return
    }

    const result = await fetchModels()
    if (result.length > 0) {
      setConnectionStatus('success')
      // Auto-select first model as default if not set
      if (!defaultModel) setDefaultModel(result[0].id)
      if (!opusModel) setOpusModel(result[0].id)
      if (!sonnetModel) setSonnetModel(result[0].id)
      if (!haikuModel) setHaikuModel(result[0].id)
    } else {
      setConnectionStatus('error')
      const err = useSettingsStore.getState().modelsError
      if (err) setConnectionError(err)
      else setConnectionErrorKey('setupWizard.noModelsFound')
    }
  }, [baseUrl, authToken, saveDefaultProfile, fetchModels, defaultModel, opusModel, sonnetModel, haikuModel])

  // Debounced auto-fetch
  useEffect(() => {
    if (!baseUrl.trim() || !authToken.trim()) {
      setConnectionStatus(null)
      return
    }
    const timer = setTimeout(tryFetchModels, 800)
    return () => clearTimeout(timer)
  }, [baseUrl, authToken]) // eslint-disable-line react-hooks/exhaustive-deps

  const handleFinish = async () => {
    setSaving(true)
    try {
      await saveDefaultProfile({
        ANTHROPIC_BASE_URL: baseUrl.trim(),
        ANTHROPIC_AUTH_TOKEN: authToken.trim(),
        ANTHROPIC_MODEL: defaultModel,
        ANTHROPIC_DEFAULT_OPUS_MODEL: opusModel,
        ANTHROPIC_DEFAULT_SONNET_MODEL: sonnetModel,
        ANTHROPIC_DEFAULT_HAIKU_MODEL: haikuModel,
      })
      if (visionModel) await saveVisionModel(visionModel)
      await useSettingsStore.getState().fetchEnvStatus()
      if (onComplete) onComplete()
    } catch {
      // Error handled by store
    } finally {
      setSaving(false)
    }
  }

  const handleDismiss = () => {
    safeStorage.setItem('env-setup-dismissed', String(Date.now()))
    onDismissed()
    if (onComplete) onComplete()
  }

  const inputStyle = {
    width: '100%',
    padding: '8px 12px',
    background: 'var(--bg-elevated)',
    border: '1px solid var(--border)',
    borderRadius: 4,
    color: 'var(--text-primary)',
    fontSize: 13,
    fontFamily: 'var(--font-ui)',
    outline: 'none',
    boxSizing: 'border-box',
  }

  const labelStyle = {
    display: 'block',
    marginBottom: 4,
    color: 'var(--text-secondary)',
    fontSize: 11,
    fontWeight: 600,
    textTransform: 'uppercase',
    letterSpacing: '0.06em',
  }

  return (
    <div
      ref={backdropRef}
      className="fixed inset-0 flex items-center justify-center"
      style={{
        background: 'var(--bg-overlay)',
        backdropFilter: 'blur(4px)',
        zIndex: 200,
        pointerEvents: active ? 'auto' : 'none',
      }}
    >
      <div
        ref={panelRef}
        style={{
          width: 480,
          maxWidth: 'calc(100vw - 32px)',
          maxHeight: '80vh',
          overflowY: 'auto',
          background: 'var(--bg-surface)',
          border: '1px solid var(--border)',
          borderRadius: 4,
        }}
      >
        {/* Header */}
        <div className="flex items-center gap-2 px-6 pt-6 pb-4">
          <Bot size={20} strokeWidth={1.5} style={{ color: 'var(--blue)' }} />
          <span className="font-bold" style={{ color: 'var(--text-primary)', fontSize: 16 }}>
            {t('setupWizard.title')}
          </span>
          <div className="flex-1" />
          <div className="flex items-center gap-3">
            <LanguageToggleButton />
            {/* Step indicator */}
            <div
              className="flex items-center gap-1"
              role="progressbar"
              aria-valuemin={1}
              aria-valuemax={3}
              aria-valuenow={step}
              aria-label={t('setupWizard.stepProgress', { step })}
            >
              {[1, 2, 3].map((s) => (
                <div
                  key={s}
                  style={{
                    width: s === step ? 24 : 8,
                    height: 4,
                    borderRadius: 2,
                    background: s <= step ? 'var(--blue)' : 'var(--border)',
                    transition: 'all 200ms ease',
                  }}
                />
              ))}
            </div>
          </div>
        </div>

        <div className="px-6 pb-6">
          <StepSlide stepKey={step}>
          {/* Step 1: Connection */}
          {step === 1 && (
            <div className="flex flex-col gap-4">
              <p className="text-xs" style={{ color: 'var(--text-secondary)', margin: 0 }}>
                {t('setupWizard.connectionDescription')}
              </p>
              <div>
                <label style={labelStyle}>{t('setupWizard.baseUrl')}</label>
                <input
                  type="text"
                  value={baseUrl}
                  onChange={(e) => setBaseUrl(e.target.value)}
                  placeholder="http://your-api-server:port/"
                  style={inputStyle}
                  autoFocus
                  autoComplete="url"
                />
              </div>
              <div>
                <label style={labelStyle}>{t('setupWizard.authToken')}</label>
                <div className="relative">
                  <input
                    type={showToken ? 'text' : 'password'}
                    value={authToken}
                    onChange={(e) => setAuthToken(e.target.value)}
                    placeholder="sk-..."
                    style={{ ...inputStyle, paddingRight: 36 }}
                    autoComplete="one-time-code"
                  />
                  <button
                    className="absolute flex items-center justify-center"
                    style={{
                      right: 8,
                      top: '50%',
                      transform: 'translateY(-50%)',
                      background: 'transparent',
                      border: 'none',
                      cursor: 'pointer',
                      color: 'var(--text-dim)',
                      padding: 0,
                    }}
                    onClick={() => setShowToken(!showToken)}
                    type="button"
                    aria-label={t(showToken ? 'setupWizard.hideToken' : 'setupWizard.showToken')}
                  >
                    {showToken ? <EyeOff size={14} strokeWidth={1.5} /> : <Eye size={14} strokeWidth={1.5} />}
                  </button>
                </div>
              </div>

              {/* Connection status */}
              {connectionStatus && (
                <div
                  className="flex items-center gap-2 px-3 py-2"
                  style={{
                    borderLeft: `2px solid ${connectionStatus === 'success' ? 'var(--green)' : connectionStatus === 'error' ? 'var(--red)' : 'var(--yellow)'}`,
                    background: 'var(--bg-elevated)',
                    borderRadius: 2,
                  }}
                >
                  {connectionStatus === 'loading' && (
                    <span className="text-xs" style={{ color: 'var(--yellow)' }}>{t('setupWizard.connecting')}</span>
                  )}
                  {connectionStatus === 'success' && (
                    <>
                      <Check size={12} strokeWidth={1.5} style={{ color: 'var(--green)' }} />
                      <span className="text-xs" style={{ color: 'var(--green)' }}>
                        {t('setupWizard.connected', { count: models.length })}
                      </span>
                    </>
                  )}
                  {connectionStatus === 'error' && (
                    <>
                      <AlertCircle size={12} strokeWidth={1.5} style={{ color: 'var(--red)' }} />
                      <span className="text-xs" style={{ color: 'var(--red)' }}>
                        {connectionErrorKey
                          ? t(connectionErrorKey)
                          : connectionError || t('setupWizard.connectionFailed')}
                      </span>
                    </>
                  )}
                </div>
              )}

              <div className="flex items-center justify-between pt-2">
                <button
                  className="text-xs"
                  style={{
                    background: 'transparent',
                    border: 'none',
                    color: 'var(--text-dim)',
                    cursor: 'pointer',
                    padding: '4px 8px',
                  }}
                  onClick={handleDismiss}
                >
                  {t('setupWizard.skipForNow')}
                </button>
                <button
                  className="flex items-center gap-1 px-4 py-2 text-xs font-semibold"
                  disabled={connectionStatus !== 'success'}
                  style={{
                    background: connectionStatus === 'success' ? 'var(--blue)' : 'var(--bg-elevated)',
                    color: connectionStatus === 'success' ? 'var(--text-inverse)' : 'var(--text-dim)',
                    border: 'none',
                    borderRadius: 4,
                    cursor: connectionStatus === 'success' ? 'pointer' : 'default',
                    opacity: connectionStatus === 'success' ? 1 : 0.5,
                    transition: 'opacity 150ms ease',
                  }}
                  onClick={() => setStep(2)}
                >
                  {t('setupWizard.next')} <ChevronRight size={12} strokeWidth={1.5} />
                </button>
              </div>
            </div>
          )}

          {/* Step 2: Model Selection */}
          {step === 2 && (
            <div className="flex flex-col gap-4">
              <p className="text-xs" style={{ color: 'var(--text-secondary)', margin: 0 }}>
                {t('setupWizard.modelDescription')}
              </p>
              {[
                { key: 'default', label: t('setupWizard.defaultModel'), value: defaultModel, setter: setDefaultModel },
                { key: 'opus', label: t('setupWizard.opusModel'), value: opusModel, setter: setOpusModel },
                { key: 'sonnet', label: t('setupWizard.sonnetModel'), value: sonnetModel, setter: setSonnetModel },
                { key: 'haiku', label: t('setupWizard.haikuModel'), value: haikuModel, setter: setHaikuModel },
              ].map(({ key, label, value, setter }) => (
                <FilterableModelSelect
                  key={key}
                  label={label}
                  models={models}
                  value={value}
                  onChange={setter}
                  labelStyle={labelStyle}
                  inputStyle={inputStyle}
                />
              ))}
              <div style={{ borderBottom: '1px solid var(--border)' }} />
              <span className="text-xs font-light" style={{ color: 'var(--text-dim)' }}>
                {t('setupWizard.visionOptional')}
              </span>
              <FilterableModelSelect
                label={t('setupWizard.visionModel')}
                models={models}
                value={visionModel}
                onChange={setVisionModel}
                labelStyle={labelStyle}
                inputStyle={inputStyle}
              />

              <div className="flex items-center justify-between pt-2">
                <button
                  className="flex items-center gap-1 px-4 py-2 text-xs"
                  style={{
                    background: 'transparent',
                    border: '1px solid var(--border)',
                    borderRadius: 4,
                    color: 'var(--text-secondary)',
                    cursor: 'pointer',
                  }}
                  onClick={() => setStep(1)}
                >
                  <ChevronLeft size={12} strokeWidth={1.5} /> {t('setupWizard.back')}
                </button>
                <button
                  className="flex items-center gap-1 px-4 py-2 text-xs font-semibold"
                  disabled={!defaultModel}
                  style={{
                    background: defaultModel ? 'var(--blue)' : 'var(--bg-elevated)',
                    color: defaultModel ? 'var(--text-inverse)' : 'var(--text-dim)',
                    border: 'none',
                    borderRadius: 4,
                    cursor: defaultModel ? 'pointer' : 'default',
                    opacity: defaultModel ? 1 : 0.5,
                  }}
                  onClick={() => setStep(3)}
                >
                  {t('setupWizard.next')} <ChevronRight size={12} strokeWidth={1.5} />
                </button>
              </div>
            </div>
          )}

          {/* Step 3: Confirmation */}
          {step === 3 && (
            <div className="flex flex-col gap-4">
              <p className="text-xs" style={{ color: 'var(--text-secondary)', margin: 0 }}>
                {t('setupWizard.reviewDescription')}
              </p>
              <div
                className="flex flex-col gap-2 px-3 py-3"
                style={{ background: 'var(--bg-elevated)', borderRadius: 4 }}
              >
                {[
                  { key: 'baseUrl', label: t('setupWizard.baseUrl'), value: baseUrl },
                  { key: 'default', label: t('setupWizard.defaultShort'), value: defaultModel },
                  { key: 'opus', label: t('setupWizard.opusShort'), value: opusModel },
                  { key: 'sonnet', label: t('setupWizard.sonnetShort'), value: sonnetModel },
                  { key: 'haiku', label: t('setupWizard.haikuShort'), value: haikuModel },
                ].map(({ key, label, value }) => (
                  <div key={key} className="flex items-center gap-2">
                    <span className="text-xs flex-shrink-0" style={{ color: 'var(--text-dim)', width: 60, fontWeight: 600 }}>
                      {label}
                    </span>
                    <span
                      className="text-xs truncate"
                      style={{ color: 'var(--text-primary)', fontFamily: 'var(--font-code)' }}
                    >
                      {value || '—'}
                    </span>
                  </div>
                ))}
              </div>

              <div className="flex items-center justify-between pt-2">
                <button
                  className="flex items-center gap-1 px-4 py-2 text-xs"
                  style={{
                    background: 'transparent',
                    border: '1px solid var(--border)',
                    borderRadius: 4,
                    color: 'var(--text-secondary)',
                    cursor: 'pointer',
                  }}
                  onClick={() => setStep(2)}
                >
                  <ChevronLeft size={12} strokeWidth={1.5} /> {t('setupWizard.back')}
                </button>
                <button
                  className="px-4 py-2 text-xs font-semibold"
                  disabled={saving}
                  style={{
                    background: 'var(--green)',
                    color: 'var(--text-inverse)',
                    border: 'none',
                    borderRadius: 4,
                    cursor: saving ? 'default' : 'pointer',
                    opacity: saving ? 0.6 : 1,
                    transition: 'opacity 150ms ease',
                  }}
                  onClick={handleFinish}
                >
                  {saving ? t('setupWizard.saving') : t('setupWizard.finishSetup')}
                </button>
              </div>
            </div>
          )}
          </StepSlide>
        </div>
      </div>
    </div>
  )
}

// Shell: owns the dismissed latch and the enter/exit animation envelope.
// The body (and all its form state) mounts fresh per open and stays mounted
// only while the exit animation plays.
export default function SetupWizardModal({ open = true, onComplete }) {
  const [dismissed, setDismissed] = useState(false)
  const visible = open && !dismissed

  // Re-arm the latch when the wizard is reopened later.
  useEffect(() => {
    if (open) setDismissed(false)
  }, [open])

  const { mounted, panelRef, backdropRef } = useOverlayTransition({ open: visible, variant: 'scale' })
  if (!mounted) return null

  return (
    <SetupWizardBody
      active={visible}
      panelRef={panelRef}
      backdropRef={backdropRef}
      onComplete={onComplete}
      onDismissed={() => setDismissed(true)}
    />
  )
}
