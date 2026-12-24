import _rdcmonitor as monitor
state={'n':0}
def on_draw(call):
    state['n']+=1
    if state['n']==1 or state['n']%1000==0:
        monitor.log('cod heartbeat draws=%d'%state['n'])
monitor.on('ID3D12GraphicsCommandList::DrawIndexedInstanced', on_draw)
monitor.log('cod heartbeat loaded')
