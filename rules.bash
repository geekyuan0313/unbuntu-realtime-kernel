# Sourced on every Tab by the standalone and franka.sh completion functions.
local action word cur used
local -a choices=()
COMPREPLY=()
cur=${COMP_WORDS[COMP_CWORD]}
action=${COMP_WORDS[rt_offset]-}
if (( COMP_CWORD == rt_offset )); then
    choices=(detect deploy test restore --help)
else
    used=" ${COMP_WORDS[*]:rt_offset+1:COMP_CWORD-rt_offset-1} "
    [[ $used != *' --help '* ]] || return 0
    case $action in
        deploy|test)
            [[ $used == *' --gpu '* ]] || choices+=(--gpu)
            if [[ $used != *' --long '* && $used != *' --quick '* ]]; then
                choices+=(--long)
                [[ $action != test ]] || choices+=(--quick)
            fi
            choices+=(--help) ;;
        detect|restore) choices=(--help) ;;
    esac
fi
for word in "${choices[@]}"; do
    if [[ $word == "$cur"* ]]; then
        COMPREPLY+=("$word")
    fi
done
return 0
