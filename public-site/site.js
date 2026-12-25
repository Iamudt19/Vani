const form = document.querySelector('form')
const phone = document.querySelector('#phone')
const code = document.querySelector('#code')
const message = document.querySelector('[role=status]')
const challenge = document.querySelector('.cf-turnstile')
const [submit, reset] = form.querySelectorAll('button')

reset.onclick = () => location.reload()
form.onsubmit = async event => {
  event.preventDefault()
  if (submit.disabled) return
  const checking = !code.disabled
  const payload = {phone: '+91' + phone.value}
  if (checking) payload.code = code.value
  else payload.challenge = new FormData(form).get('cf-turnstile-response')
  if (!checking && !payload.challenge) {
    message.textContent = 'Please complete the security check first.'
    return
  }
  submit.disabled = reset.disabled = phone.readOnly = true
  message.textContent = checking ? 'Verifying…' : 'Sending…'
  try {
    const response = await fetch(checking ? '/api/request' : '/api/code', {
      method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify(payload), signal: AbortSignal.timeout(25000)
    })
    if (!response.ok) {
      message.textContent = response.status === 429 ? 'Too many attempts. Please try later.'
        : checking ? 'Verification failed. Check the code or request another.'
        : 'Unable to send a code. Check your number and try later.'
      return
    }
    const result = await response.json()
    if (checking && result.pending) {
      form.hidden = true
      message.textContent = 'Your callback request is pending. Your appointment has yet to be confirmed.'
    } else if (!checking && result.sent) {
      challenge.hidden = true
      code.disabled = code.parentElement.hidden = reset.hidden = false
      code.required = true
      submit.textContent = 'Verify and request a callback'
      message.textContent = 'Enter the code sent to your phone.'
      code.focus()
    } else throw new Error()
  } catch {
    message.textContent = 'Could not confirm the result. Please try again later.'
  } finally {
    submit.disabled = reset.disabled = false
    phone.readOnly = !code.disabled
    if (code.disabled) window.turnstile?.reset()
  }
}
