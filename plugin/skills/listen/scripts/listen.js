// Prints a line for each thing that lands in a Hotline inbox, and why the socket closed.
//   node listen.js [--stay] <url>      the url is what a2a://inbox/_listen gave
// It ends at the first line, since some harnesses wake a chat only when a command ends.
// --stay keeps it open, for one that wakes a chat on each line.
const stay = process.argv.includes('--stay')
const url = process.argv.at(-1)

if (typeof WebSocket === 'undefined') {
  console.log(`listen.js needs Node 22 or newer, and this is ${process.version}`)
  process.exit(1)
}

const socket = new WebSocket(url)
socket.onopen = () => console.log('listening')
socket.onmessage = ({ data }) => {
  console.log(data)
  if (!stay) socket.close()
}
socket.onclose = ({ code, reason }) => console.log('closed', code, reason)
