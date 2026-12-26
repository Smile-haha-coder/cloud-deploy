NAME='qc_cloud-gateway'; IMG='cloud-gateway-prod:2.2.3_release'; RT=300; IV=4; BSTATE='none'; BSTART=''; BCOMP=''; BTASKS='sngdrk021y5pdcx967sx2q1v9'
set +e
echo "__CDP_LOG__ 检测滚动更新（最多 ${RT}s，间隔 ${IV}s）· 不调用健康监测"
echo "__CDP_LOG__ 成功条件：期望镜像 Running 达副本，且旧实例已退出（不必等 UpdateStatus=completed）"
echo "__CDP_LOG__ 期望镜像: $IMG"
echo "__CDP_LOG__ 部署前 UpdateStatus: ${BSTATE:-无} started=${BSTART:-?} completed=${BCOMP:-?}"
echo "__CDP_LOG__ 部署前运行任务: ${BTASKS:-无}"
san(){ printf "%s" "$1" | tr -d "\r\n" | tr "|" "/"; }
dump_ps(){
  echo "【任务明细】"
  docker service ps "$NAME" --no-trunc --format "{{.ID}}  {{.Name}}  {{.Node}}  {{.DesiredState}}  {{.CurrentState}}  {{.Error}}  {{.Image}}" 2>/dev/null | head -n 16 | sed "s/^/  /"
}
emit_roll(){
  echo "__CDP_ROLL__ $(san "$NAME")|$(san "$IMG")|$(san "${SPECIMG:-}")|$(san "${USTATE:-}")|$(san "${UMSG:-}")|${WANT:-0}|${RUNN:-0}|${NEWN:-0}|${OLDN:-0}|${STARTN:-0}|${FAILN:-0}|${LEFT:-0}|${RT:-0}|${IV:-4}|${TASKOK:-0}|${STABLE:-0}|${OK:-0}|$(san "${REASON:-}")"
  printf "%s" "$TBUF"
  echo "__CDP_ROLL_END__"
}
sleep 2
END=$(( $(date +%s) + RT )); OK=0; STABLE=0; RUNN=0; NEWN=0; OLDN=0; STARTN=0; FAILN=0; WANT=1; TASKOK=0
USTATE=""; UMSG=""; FAILHINT=""; LAST=""; LASTT=0; REASON=""; SPECIMG=""; TBUF=""; LEFT=$RT
SPEC_MISS=0; FAILSTABLE=0; STUCK=0
SPEC_MISS=0; FAIL_SEEN=0
while :; do
  NOW=$(date +%s); LEFT=$(( END - NOW )); [ "$LEFT" -lt 0 ] && LEFT=0
  if ! docker service inspect "$NAME" >/dev/null 2>&1; then
    MSG="等待服务出现"; TBUF=""; TASKOK=0; USTATE="waiting"
    emit_roll
    if [ "$MSG" != "$LAST" ] || [ $(( NOW - LASTT )) -ge 20 ]; then
      echo "__CDP_LOG__ 检测滚动 · $MSG · 剩余 ${LEFT}s"; LAST=$MSG; LASTT=$NOW
    fi
    [ "$NOW" -ge "$END" ] && REASON="服务未出现" && break
    sleep "$IV"; continue
  fi
  UINFO=$(docker service inspect "$NAME" --format "{{if .UpdateStatus}}{{.UpdateStatus.State}}|{{.UpdateStatus.StartedAt}}|{{.UpdateStatus.CompletedAt}}|{{.UpdateStatus.Message}}{{end}}" 2>/dev/null)
  USTATE=${UINFO%%|*}; REST=${UINFO#*|}
  USTART=${REST%%|*}; REST=${REST#*|}
  UCOMP=${REST%%|*}; UMSG=${REST#*|}
  case "$USTATE" in
    paused|rollback_paused)
      REASON="中止"; OK=0; TASKOK=0; emit_roll
      echo "__CDP_LOG__ 【滚动状态】${USTATE}"; echo "__CDP_LOG__ 【更新说明】${UMSG:-无}"
      dump_ps | sed "s/^/__CDP_LOG__ /"
      echo "__CDP_ERR__ 滚动更新中止（${USTATE}）：${UMSG:-无详细信息}"; break ;;
    rollback_started|rollback_completed)
      REASON="回滚"; OK=0; TASKOK=0; emit_roll
      echo "__CDP_LOG__ 【滚动状态】${USTATE}"; echo "__CDP_LOG__ 【更新说明】${UMSG:-无}"
      dump_ps | sed "s/^/__CDP_LOG__ /"
      echo "__CDP_ERR__ 已回滚（${USTATE}）：${UMSG:-新任务失败，Swarm 已回到上一版本}"; break ;;
  esac
  GLOB=$(docker service inspect "$NAME" --format "{{if .Spec.Mode.Global}}1{{end}}" 2>/dev/null)
  WANT=$(docker service inspect "$NAME" --format "{{if .Spec.Mode.Replicated}}{{.Spec.Mode.Replicated.Replicas}}{{end}}" 2>/dev/null)
  case "$WANT" in ''|0|'<no value>'|'<nil>') WANT=1 ;; esac
  [ "$GLOB" = 1 ] && WANT=1
  SPECIMG=$(docker service inspect "$NAME" --format "{{.Spec.TaskTemplate.ContainerSpec.Image}}" 2>/dev/null)
  PS=$(docker service ps "$NAME" --no-trunc --format "{{.ID}}|{{.Node}}|{{.CurrentState}}|{{.DesiredState}}|{{.Image}}|{{.Error}}" 2>/dev/null)
  RUNN=0; NEWN=0; OLDN=0; STARTN=0; FAILN=0; FAILHINT=""; TBUF=""
  SEEN=""
  while IFS="|" read -r TID NODE ST DES TIMG ERR; do
    [ -z "$TID" ] && continue
    case ",$SEEN," in *",$TID,"*) continue ;; esac
    SEEN="${SEEN:+$SEEN,}$TID"
    desl=$(printf "%s" "$DES" | tr "A-Z" "a-z")
    stl=$(printf "%s" "$ST" | tr "A-Z" "a-z")
    live=0
    case "$stl" in
      running*|pending*|prepar*|start*|assigned*|accepted*|new*|allocat*|ready*) live=1 ;;
    esac
    MATCH=0; [ -n "$IMG" ] && case "$TIMG" in *"$IMG"*) MATCH=1 ;; esac
    recentfail=0
    case "$stl" in
      failed*|rejected*)
        case "$stl" in
          *hour*|*day*|*week*|*month*) recentfail=0 ;;
          *second*|*minute*|*less than*) recentfail=1 ;;
        esac ;;
    esac
    if [ "$live" != 1 ]; then
      if [ "$recentfail" = 1 ]; then
        kind=fail; FAILN=$((FAILN+1)); [ -n "$ERR" ] && FAILHINT="$ERR"
        TBUF="${TBUF}__CDP_ROLL_TASK__ $(san "$TID")|$(san "$NODE")|$(san "$DES")|$(san "$ST")|$(san "$TIMG")|${kind}|$(san "$ERR")"$'\n'
      fi
      continue
    fi
    kind=other
    case "$stl" in
      running*)
        if [ "$MATCH" = 1 ]; then
          RUNN=$((RUNN+1)); kind=new
          ISOLD=0; case ",$BTASKS," in *",$TID,"*) ISOLD=1 ;; esac
          if [ "$ISOLD" != 1 ]; then NEWN=$((NEWN+1)); fi
        else
          kind=old; OLDN=$((OLDN+1))
        fi ;;
      *) kind=start; STARTN=$((STARTN+1)) ;;
    esac
    TBUF="${TBUF}__CDP_ROLL_TASK__ $(san "$TID")|$(san "$NODE")|$(san "$DES")|$(san "$ST")|$(san "$TIMG")|${kind}|$(san "$ERR")"$'\n'
  done <<EOF
$PS
EOF
  TASKOK=0
  if [ -n "$IMG" ] && [ "$RUNN" -ge "$WANT" ] && [ "$OLDN" -eq 0 ] && [ "$STARTN" -eq 0 ]; then TASKOK=1; fi
  if [ "$TASKOK" = 1 ]; then
    if [ "$NEWN" -eq 0 ]; then
      OK=1; REASON="already"; LEFT=0; UMSG=""; emit_roll
      echo "__CDP_LOG__ 【判定】运行中版本已是 $IMG，跳过等待直接成功"
      break
    fi
    STABLE=$((STABLE+1))
    if [ "$STABLE" -ge 2 ]; then OK=1; LEFT=0; UMSG=""; emit_roll; break; fi
  else
    STABLE=0
  fi
  SPECOK=0; case "$SPECIMG" in *"$IMG"*) SPECOK=1 ;; esac
  if [ -n "$IMG" ] && [ -n "$SPECIMG" ] && [ "$SPECOK" != 1 ]; then
    SPEC_MISS=$((SPEC_MISS+1))
    if [ "$SPEC_MISS" -ge 3 ]; then
      REASON="规格未更新到期望镜像"
      FAILHINT="规格仍是 ${SPECIMG}，期望 $IMG。stack 没有改到本服务，不会拉新任务"
      break
    fi
  else SPEC_MISS=0; fi
  if [ "$FAILN" -gt 0 ] && [ "$RUNN" -eq 0 ] && [ "$STARTN" -eq 0 ]; then
    FAILSTABLE=$((FAILSTABLE+1))
    if [ "$FAILSTABLE" -ge 3 ]; then REASON="新任务失败"; break; fi
  else FAILSTABLE=0; fi
  if [ "$SPECOK" = 1 ] && [ "$NEWN" -eq 0 ] && [ "$STARTN" -eq 0 ] && [ "$OLDN" -gt 0 ] && [ "$FAILN" -eq 0 ]; then
    STUCK=$((STUCK+1))
    if [ "$STUCK" -ge 10 ]; then
      REASON="规格已更新但未创建新任务"
      FAILHINT="UpdateStatus=${USTATE:-无}，旧实例仍 Running。更新可能被暂停"
      break
    fi
  else STUCK=0; fi
  emit_roll
  MSG="Update=${USTATE:-无} Running新镜像 ${RUNN}/${WANT} 新任务 ${NEWN} 旧实例 ${OLDN} 启动中 ${STARTN} 失败 ${FAILN} 稳定 ${STABLE}"
  [ -n "$UMSG" ] && MSG="$MSG · ${UMSG}"
  if [ "$MSG" != "$LAST" ] || [ $(( NOW - LASTT )) -ge 20 ]; then
    echo "__CDP_LOG__ 【滚动状态】${USTATE:-无}  剩余 ${LEFT}s"
    [ -n "$UMSG" ] && echo "__CDP_LOG__ 【更新说明】$UMSG"
    echo "__CDP_LOG__ 【副本】期望 ${WANT}  新镜像Running ${RUNN}  新任务 ${NEWN}  旧实例仍Running ${OLDN}  启动中 ${STARTN}  失败 ${FAILN}"
    echo "__CDP_LOG__ 【镜像】期望 $IMG  规格 ${SPECIMG:-?}"
    if [ "$TASKOK" = 1 ]; then echo "__CDP_LOG__ 【判定】新镜像已 Running 且旧实例已退出，确认稳定 ${STABLE}/2"; fi
    [ -n "$FAILHINT" ] && echo "__CDP_LOG__ 【失败原因】$FAILHINT"
    dump_ps | sed "s/^/__CDP_LOG__ /"
    LAST=$MSG; LASTT=$NOW
  fi
  [ "$NOW" -ge "$END" ] && REASON="超时未完成滚动" && break
  sleep "$IV"
done
if [ "$OK" = 1 ]; then
  LEFT=0; UMSG=""
  if [ "$REASON" = already ]; then SUM="版本已是当前运行 · $IMG · Running ${RUNN}/${WANT}"
  elif [ "$USTATE" = updating ]; then SUM="滚动完成 · 新任务 Running ${RUNN}/${WANT}（Swarm 仍 updating，按任务状态判定成功） · $IMG"
  else SUM="滚动完成 · ${USTATE:-created} · Running ${RUNN}/${WANT} · $IMG · 新任务 ${NEWN}"; fi
  emit_roll
  echo "__CDP_READY__ $SUM"
  echo "__CDP_LOG__ 【结果】成功 · $SUM"
  dump_ps | sed "s/^/__CDP_LOG__ /"
  exit 0
fi
if [ "$REASON" = "中止" ] || [ "$REASON" = "回滚" ]; then exit 6; fi
if [ -z "$REASON" ]; then
  SPECOK=0; case "$SPECIMG" in *"$IMG"*) SPECOK=1 ;; esac
  if [ -n "$SPECIMG" ] && [ "$SPECOK" != 1 ]; then REASON="规格未更新到期望镜像"
  elif [ "$FAILN" -gt 0 ] && [ "$RUNN" -eq 0 ]; then REASON="新任务失败"
  elif [ "$NEWN" -eq 0 ]; then REASON="未观察到滚动更新（规格可能未变，同机旧任务仍在）"
  elif [ "$RUNN" -lt "$WANT" ]; then REASON="新镜像副本不足 ${RUNN}/${WANT}"
  else REASON="滚动未收敛"; fi
fi
OK=0; TASKOK=0; emit_roll
echo "__CDP_LOG__ 【结果】失败 · $REASON"
echo "__CDP_LOG__ 【滚动状态】${USTATE:-无}  ${UMSG}"
echo "__CDP_LOG__ 【副本】期望 ${WANT:-?}  新镜像Running ${RUNN:-0}  新任务 ${NEWN:-0}  旧实例 ${OLDN:-0}  失败 ${FAILN:-0}"
echo "__CDP_LOG__ 【镜像】期望 $IMG"
[ -n "$FAILHINT" ] && echo "__CDP_LOG__ 【失败原因】$FAILHINT"
echo "__CDP_ERR__ 滚动更新失败（${RT}s）：$REASON · Update=${USTATE:-无} · Running新镜像 ${RUNN:-0}/${WANT:-?} · 新任务 ${NEWN:-0} · 旧实例 ${OLDN:-0}${FAILHINT:+ · $FAILHINT}"
dump_ps | sed "s/^/__CDP_LOG__ /"
docker service inspect "$NAME" --format "{{json .UpdateStatus}}" 2>/dev/null | sed "s/^/__CDP_LOG__ UpdateStatus /"
docker service logs --tail 20 "$NAME" 2>/dev/null | tail -n 20 | cut -c1-240 | sed "s/^/__CDP_SVCLOG__ /"
exit 6
